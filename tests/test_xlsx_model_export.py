"""The Excel export: formulas must reproduce the Python engine, and the file must be a valid workbook."""

import io
import re
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from click.testing import CliRunner

from ideastress.cli import main
from ideastress.domain.models import BusinessType, FinancialInputs
from ideastress.finance.engine import run_scenario
from ideastress.ledger.diff import load_ledger_yaml
from ideastress.reports.xlsx_model import SCENARIOS, build_model_workbook, evaluated_workbook, export_model_xlsx

ROOT = Path(__file__).resolve().parents[1]
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
SUMMARY_ROWS = {  # scenario-sheet cell -> ScenarioMetrics field
    "B19": "unit_contribution_margin", "B20": "gross_margin_pct", "B21": "break_even_units", "B22": "cac",
    "B23": "ltv", "B24": "ltv_to_cac", "B25": "cac_payback_months", "B27": "total_revenue",
    "B28": "total_net_cash_flow", "B29": "ending_cash_balance", "B30": "min_cash_balance", "B31": "runway_months",
    "B32": "month_12_mrr", "B33": "month_12_arr_run_rate",
}


def ledger_inputs():
    cases = [(p.stem, load_ledger_yaml(p).financials) for p in sorted((ROOT / "examples").glob("*.yaml"))]
    cases += [
        ("marketplace_visitors_tax", FinancialInputs(
            business_type=BusinessType.MARKETPLACE, unit_price=Decimal("120"), take_rate=Decimal("0.12"),
            variable_cost_per_unit=Decimal("1.5"), fixed_monthly_costs=Decimal("600"), monthly_visitors=9000,
            conversion_rate=Decimal("0.013"), monthly_acquisition_spend=Decimal("900"), effective_tax_rate=Decimal("0.21"),
            payment_processor="stripe_us", starting_cash=Decimal("5000"), horizon_months=18)),
        ("saas_observed_cac_profitable", FinancialInputs(
            business_type=BusinessType.SAAS, unit_price=Decimal("99"), variable_cost_per_unit=Decimal("7"),
            fixed_monthly_costs=Decimal("1500"), starting_customers=80, monthly_new_customers=25, observed_cac=Decimal("140"),
            monthly_churn_rate=Decimal("0.035"), effective_tax_rate=Decimal("0.25"), us_payroll_tax_burden_pct=Decimal("0.0765"),
            payment_processor="stripe_saas", starting_cash=Decimal("20000"), horizon_months=24)),
        ("ecommerce_negative_margin", FinancialInputs(
            business_type=BusinessType.ECOMMERCE, unit_price=Decimal("20"), variable_cost_per_unit=Decimal("22"),
            fixed_monthly_costs=Decimal("300"), monthly_new_customers=40, monthly_acquisition_spend=Decimal("0"),
            starting_cash=Decimal("3000"), horizon_months=6)),
    ]
    return cases


def as_number(v):
    return None if isinstance(v, str) else v


def check_formulas_reproduce_the_engine(name, inputs):
    sheets, names = build_model_workbook(inputs)
    wb = evaluated_workbook(sheets, names)
    mults = {"Base": {}, "Conservative": dict(price_mult=Decimal("0.90"), new_cust_mult=Decimal("0.65"), var_cost_mult=Decimal("1.15"),
                                              fixed_cost_mult=Decimal("1.10"), acq_spend_mult=Decimal("1.25"), churn_mult=Decimal("1.35")),
             "Optimistic": dict(price_mult=Decimal("1.10"), new_cust_mult=Decimal("1.30"), var_cost_mult=Decimal("0.95"),
                                fixed_cost_mult=Decimal("1.00"), acq_spend_mult=Decimal("0.90"), churn_mult=Decimal("0.80"))}
    assert [s for s, _ in SCENARIOS] == ["Base", "Conservative", "Optimistic"]
    for scen, kwargs in mults.items():
        expected = run_scenario(inputs, **kwargs)
        for k, proj in enumerate(expected.projections):
            row = 37 + k
            got = {col: wb.value(scen, f"{col}{row}") for col in "CDEFGHMN"}
            assert got["E"] == proj.active_customers, (name, scen, proj.month)
            assert got["C"] == proj.churned_customers, (name, scen, proj.month)
            assert got["D"] == proj.new_customers
            for col, field in (("F", "revenue"), ("G", "cogs"), ("H", "gross_profit"), ("M", "net_cash_flow"), ("N", "ending_cash")):
                assert abs(got[col] - float(getattr(proj, field))) <= 0.006, (name, scen, proj.month, field, got[col], getattr(proj, field))
        for cell, field in SUMMARY_ROWS.items():
            want = getattr(expected, field)
            got = wb.value(scen, cell)
            if want is None:
                assert isinstance(got, str), (name, scen, field, got)
            else:
                assert as_number(got) is not None and abs(got - float(want)) <= 0.011, (name, scen, field, got, want)
        assert wb.value(scen, "B34") == ("yes" if expected.min_cash_balance >= 0 else "no")


def check_summary_sheet_points_at_the_scenarios():
    inputs = load_ledger_yaml(ROOT / "examples" / "saas_accounting.yaml").financials
    sheets, names = build_model_workbook(inputs)
    wb = evaluated_workbook(sheets, names)
    summary = next(s for s in sheets if s.name == "Summary")
    assert summary.cells["C14"][0] == "=Base!B29"  # Ending cash, Base column
    assert wb.value("Summary", "C14") == wb.value("Base", "B29")
    assert wb.value("Summary", "B14") == wb.value("Conservative", "B29")


def check_changing_an_assumption_recalculates_every_sheet():
    inputs = load_ledger_yaml(ROOT / "examples" / "saas_accounting.yaml").financials
    sheets, names = build_model_workbook(inputs)
    assumptions = next(s for s in sheets if s.name == "Assumptions")
    sheet_ref = names["Price"][1]
    assumptions.cells[sheet_ref] = (99.0, assumptions.cells[sheet_ref][1])
    wb = evaluated_workbook(sheets, names)
    expected = run_scenario(type(inputs)(**{**dict(inputs), "unit_price": Decimal("99")}))
    assert abs(wb.value("Base", "B29") - float(expected.ending_cash_balance)) <= 0.011


def check_xlsx_file_is_well_formed_with_formulas_names_and_cached_values():
    inputs = load_ledger_yaml(ROOT / "examples" / "saas_accounting.yaml").financials
    data = export_model_xlsx(inputs, title="Bookkeeping SaaS")
    z = zipfile.ZipFile(io.BytesIO(data))
    for part in z.namelist():
        if part.endswith(".xml") or part.endswith(".rels"):
            ET.fromstring(z.read(part))  # every part parses
    workbook = ET.fromstring(z.read("xl/workbook.xml"))
    sheet_names = [s.get("name") for s in workbook.find("m:sheets", NS)]
    assert sheet_names == ["Summary", "Assumptions", "Base", "Conservative", "Optimistic", "Read me"]
    defined = {d.get("name"): d.text for d in workbook.find("m:definedNames", NS)}
    assert defined["Price"] == "Assumptions!$B$5"
    assert workbook.find("m:calcPr", NS).get("fullCalcOnLoad") == "1"
    base = ET.fromstring(z.read("xl/worksheets/sheet3.xml"))
    cells = {c.get("r"): c for c in base.iter(f"{{{NS['m']}}}c")}
    assert cells["B19"].find("m:f", NS).text == "$B$18-$B$12"
    assert float(cells["N37"].find("m:v", NS).text) > 0
    assert cells["B31"].get("t") in ("str", None)
    xml = z.read("xl/worksheets/sheet3.xml").decode()
    assert "Price" in xml and "&lt;&gt;" not in re.sub(r"<f>[^<]*</f>", "", xml)


def check_mcp_tool_writes_the_workbook(tmp_path):
    from ideastress.mcp.server import handle_tool_call

    out = tmp_path / "m.xlsx"
    res = handle_tool_call("export_model_xlsx", {"ledger_yaml_path": str(ROOT / "examples" / "saas_accounting.yaml"), "out_path": str(out)})
    assert zipfile.is_zipfile(out)
    assert res["sheets"][0] == "Summary"
    assert abs(res["headline"]["base"]["ending_cash"] - 32760.22) <= 0.011


def check_cli_export(tmp_path):
    out = tmp_path / "model.xlsx"
    res = CliRunner().invoke(main, ["export-xlsx", "--input", str(ROOT / "examples" / "local_cleaning.yaml"), "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert zipfile.is_zipfile(out)


class TestXlsxModelExport(unittest.TestCase):
    """unittest entry points (CI runs `python -m unittest discover`)."""

    def test_formulas_reproduce_the_engine(self):
        for name, inputs in ledger_inputs():
            with self.subTest(ledger=name):
                check_formulas_reproduce_the_engine(name, inputs)

    def test_summary_sheet_points_at_the_scenarios(self):
        check_summary_sheet_points_at_the_scenarios()

    def test_changing_an_assumption_recalculates_every_sheet(self):
        check_changing_an_assumption_recalculates_every_sheet()

    def test_xlsx_file_is_well_formed(self):
        check_xlsx_file_is_well_formed_with_formulas_names_and_cached_values()

    def test_mcp_tool_writes_the_workbook(self):
        with tempfile.TemporaryDirectory() as d:
            check_mcp_tool_writes_the_workbook(Path(d))

    def test_cli_export(self):
        with tempfile.TemporaryDirectory() as d:
            check_cli_export(Path(d))


if __name__ == "__main__":
    unittest.main()
