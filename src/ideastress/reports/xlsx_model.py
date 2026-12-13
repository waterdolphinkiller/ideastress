"""Export the financial model as an Excel workbook whose cells are live formulas.

Sheets:
  Summary       conservative / base / optimistic side by side (formulas pointing at the scenario sheets)
  Assumptions   every input in a yellow cell with a defined name (Price, Churn, ...) and the scenario multipliers
  Base, Conservative, Optimistic
                drivers, unit economics and a month-by-month cash-flow table, all formulas
  Read me       how the model works and its limits

Change any yellow cell in Excel, LibreOffice or Google Sheets and every sheet recalculates. The
formulas reproduce ideastress.finance.engine.run_scenario (tests check this to the cent), and each
formula cell also stores its computed value so previews that do not recalculate still show numbers.
No third-party dependency: the file is written with zipfile.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

from ideastress.domain.models import BusinessType, FinancialInputs
from ideastress.finance.engine import PAYMENT_PROCESSOR_FEES, validate_financial_inputs
from ideastress.reports.xlsx_formula import Workbook, XlError, index_to_col

# Scenario multipliers used by run_full_financial_analysis (price, new customers, variable cost,
# fixed cost, acquisition spend, churn).
SCENARIOS: List[Tuple[str, Dict[str, str]]] = [
    ("Base", {"price": "1.0", "new": "1.0", "var": "1.0", "fixed": "1.0", "acq": "1.0", "churn": "1.0"}),
    ("Conservative", {"price": "0.90", "new": "0.65", "var": "1.15", "fixed": "1.10", "acq": "1.25", "churn": "1.35"}),
    ("Optimistic", {"price": "1.10", "new": "1.30", "var": "0.95", "fixed": "1.00", "acq": "0.90", "churn": "0.80"}),
]
MULT_ROWS = [("price", "Price"), ("new", "New customers"), ("var", "Variable cost"), ("fixed", "Fixed costs"), ("acq", "Acquisition spend"), ("churn", "Monthly churn")]

# Cell styles (indexes into cellXfs in styles.xml)
S_DEFAULT, S_BOLD, S_IN_NUM, S_MONEY, S_PCT, S_IN_PCT, S_HEADER, S_INT, S_IN_INT, S_TITLE, S_IN_TEXT, S_NOTE = range(12)


def _f(value: Optional[Decimal]) -> Optional[float]:
    return None if value is None else float(value)


class _Sheet:
    def __init__(self, name: str, widths: List[float]):
        self.name = name
        self.widths = widths
        self.cells: Dict[str, Tuple[Any, int]] = {}

    def set(self, ref: str, value: Any, style: int = S_DEFAULT) -> None:
        self.cells[ref] = (value, style)


def _assumptions(inputs: FinancialInputs, names: Dict[str, Tuple[str, str]]) -> _Sheet:
    sh = _Sheet("Assumptions", [38, 16, 16, 16, 60])
    sh.set("A1", "Assumptions", S_TITLE)
    sh.set("A2", "Yellow cells are inputs. Change them and every sheet recalculates. Leave a cell empty for 'not provided'.", S_NOTE)
    sh.set("A4", "Input", S_HEADER)
    sh.set("B4", "Value", S_HEADER)
    sh.set("E4", "Notes", S_HEADER)
    fee_pct, fee_flat = PAYMENT_PROCESSOR_FEES.get(inputs.payment_processor, (Decimal("0"), Decimal("0")))
    cvr = inputs.observed_conversion_rate if inputs.observed_conversion_rate is not None else inputs.conversion_rate
    take = inputs.take_rate if inputs.take_rate is not None else Decimal("0.15")
    rows = [
        ("Price", "Unit price", _f(inputs.unit_price), S_IN_NUM, f"{inputs.currency.upper()} per customer per month (SaaS) or per order/unit"),
        ("VarCost", "Variable cost per unit", _f(inputs.variable_cost_per_unit), S_IN_NUM, "COGS, fulfillment, per-customer hosting"),
        ("PayrollBurden", "Payroll tax burden on variable cost", _f(inputs.us_payroll_tax_burden_pct), S_IN_PCT, "Added on top of the variable cost"),
        ("FeePct", "Payment fee (%)", _f(fee_pct), S_IN_PCT, f"Preset '{inputs.payment_processor}'"),
        ("FeeFlat", "Payment fee (flat per charge)", _f(fee_flat), S_IN_NUM, "Added once to the percentage fee on the scenario price"),
        ("FixedCosts", "Fixed costs per month", _f(inputs.fixed_monthly_costs), S_IN_NUM, "Rent, tools, salaries"),
        ("NewCustomers", "New customers per month", inputs.monthly_new_customers, S_IN_INT, "Used when visitors x conversion is not given"),
        ("Visitors", "Visitors per month", inputs.monthly_visitors, S_IN_INT, "Optional; with a conversion rate it replaces new customers"),
        ("CVR", "Conversion rate", _f(cvr), S_IN_PCT, "Optional; observed rate wins over the assumed one"),
        ("AcqSpend", "Acquisition spend per month", _f(inputs.monthly_acquisition_spend), S_IN_NUM, "Ads, outbound, marketing"),
        ("ObservedCAC", "Observed CAC", _f(inputs.observed_cac), S_IN_NUM, "Optional; overrides CAC, and drives spend when spend is 0"),
        ("Churn", "Monthly churn", _f(inputs.monthly_churn_rate), S_IN_PCT, "SaaS only"),
        ("RefundRate", "Refund / chargeback rate", _f(inputs.refund_rate), S_IN_PCT, ""),
        ("TakeRate", "Marketplace take rate", _f(take), S_IN_PCT, "Marketplace only"),
        ("TaxRate", "Tax reserve on monthly profit", _f(inputs.effective_tax_rate), S_IN_PCT, "Only applied in profitable months"),
        ("StartCustomers", "Starting customers", inputs.starting_customers, S_IN_INT, ""),
        ("StartCash", "Starting cash", _f(inputs.starting_cash), S_IN_NUM, ""),
        ("BizType", "Business type", inputs.business_type.value, S_IN_TEXT, "saas, ecommerce, digital_product, local_service or marketplace"),
    ]
    r = 5
    for name, label, value, style, note in rows:
        sh.set(f"A{r}", label)
        sh.set(f"B{r}", value, style)
        sh.set(f"E{r}", note, S_NOTE)
        names[name] = ("Assumptions", f"B{r}")
        r += 1
    r += 1
    sh.set(f"A{r}", "Scenario multipliers", S_HEADER)
    for i, (scen, _) in enumerate(SCENARIOS):
        sh.set(f"{index_to_col(2 + i)}{r}", scen, S_HEADER)
    sh.set(f"E{r}", "Applied to the inputs above on each scenario sheet", S_NOTE)
    mult_start = r + 1
    for j, (key, label) in enumerate(MULT_ROWS):
        sh.set(f"A{mult_start + j}", label)
        for i, (_, mults) in enumerate(SCENARIOS):
            sh.set(f"{index_to_col(2 + i)}{mult_start + j}", float(mults[key]), S_IN_NUM)
    sh.mult_start = mult_start  # type: ignore[attr-defined]
    return sh


def _scenario(name: str, col: str, mult_start: int, horizon: int) -> Tuple[_Sheet, Dict[str, str]]:
    sh = _Sheet(name, [34, 15, 12, 12, 12, 14, 14, 14, 14, 14, 14, 14, 14, 15])
    sh.set("A1", f"{name} scenario", S_TITLE)
    sh.set("A2", "All cells are formulas. Edit the yellow cells on the Assumptions sheet.", S_NOTE)
    m = {key: f"Assumptions!${col}${mult_start + j}" for j, (key, _) in enumerate(MULT_ROWS)}
    first, last = 37, 36 + horizon  # monthly table: header on row 36, months from row 37
    rows: List[Tuple[str, str, Any, int]] = [
        ("PriceMult", "Price multiplier", f"={m['price']}", S_MONEY),
        ("NewMult", "New-customer multiplier", f"={m['new']}", S_MONEY),
        ("VarMult", "Variable-cost multiplier", f"={m['var']}", S_MONEY),
        ("FixedMult", "Fixed-cost multiplier", f"={m['fixed']}", S_MONEY),
        ("AcqMult", "Acquisition-spend multiplier", f"={m['acq']}", S_MONEY),
        ("ChurnMult", "Churn multiplier", f"={m['churn']}", S_MONEY),
        ("Fee", "Payment fee per unit", '=ROUND(Price*{PriceMult}*IF(BizType="marketplace",TakeRate,1)*FeePct+FeeFlat,2)', S_MONEY),
        ("UnitVar", "Variable cost per unit (incl. fee)", "=VarCost*(1+PayrollBurden)*{VarMult}+{Fee}", S_MONEY),
        ("Fixed", "Fixed costs per month", "=FixedCosts*{FixedMult}", S_MONEY),
        ("New", "New customers per month", "=MAX(0,ROUND(IF(AND(ISNUMBER(Visitors),ISNUMBER(CVR)),ROUND(Visitors*CVR,0),NewCustomers)*{NewMult},0))", S_INT),
        ("Acq", "Acquisition spend per month", "=IF(AND(ISNUMBER(ObservedCAC),AcqSpend=0),ObservedCAC*{New}*{AcqMult},AcqSpend*{AcqMult})", S_MONEY),
        ("ChurnAdj", "Monthly churn", "=MIN(0.95,MAX(0,Churn*{ChurnMult}))", S_PCT),
        ("UnitRev", "Net revenue per unit (after refunds)", '=Price*{PriceMult}*IF(BizType="marketplace",TakeRate,1)*(1-RefundRate)', S_MONEY),
        ("Contrib", "Contribution per unit", "={UnitRev}-{UnitVar}", S_MONEY),
        ("GM", "Gross margin %", '=IF({UnitRev}>0,ROUND({Contrib}/{UnitRev}*100,2),"n/a")', S_MONEY),
        ("BreakEven", "Break-even customers/units per month", '=IF({Contrib}<=0,"not reachable",IF({Fixed}+{Acq}=0,0,ROUNDUP(({Fixed}+{Acq})/{Contrib},0)))', S_INT),
        ("CAC", "CAC", '=IF(ISNUMBER(ObservedCAC),ROUND(ObservedCAC*{AcqMult},2),IF(AND({New}>0,{Acq}>0),ROUND({Acq}/{New},2),IF({Acq}=0,0,"n/a")))', S_MONEY),
        ("LTV", "LTV (contribution / churn)", '=IF(BizType<>"saas","n/a (not recurring)",IF({Contrib}<=0,"negative unit margin",IF({ChurnAdj}<=0,"needs churn data",ROUND({Contrib}/{ChurnAdj},2))))', S_MONEY),
        ("LTVCAC", "LTV : CAC", '=IF(AND(ISNUMBER({LTV}),ISNUMBER({CAC})),IF({CAC}>0,ROUND({LTV}/{CAC},2),"n/a"),"n/a")', S_MONEY),
        ("Payback", "CAC payback (months)", '=IF(BizType="saas",IF(ISNUMBER({LTV}),IF(ISNUMBER({CAC}),IF({CAC}>0,ROUND({CAC}/{Contrib},2),0),"n/a"),"n/a"),IF(AND(ISNUMBER({CAC}),{Contrib}>0),IF({CAC}>0,ROUND({CAC}/{Contrib},2),"n/a"),"n/a"))', S_MONEY),
        ("TotalRev", "Total revenue", f"=SUM(F{first}:F{last})", S_MONEY),
        ("TotalNet", "Total net cash flow", f"=SUM(M{first}:M{last})", S_MONEY),
        ("EndCash", "Ending cash", f"=N{last}", S_MONEY),
        ("MinCash", "Lowest cash balance", f"=MIN(StartCash,N{first}:N{last})", S_MONEY),
        ("Runway", "Runway (months, at average burn)", f'=IF({{TotalNet}}/{horizon}>=0,"cash-flow positive",ROUND(StartCash/(-{{TotalNet}}/{horizon}),2))', S_MONEY),
        ("MRR", f"Month-{horizon} MRR", f'=IF(BizType="saas",ROUND(F{last},2),0)', S_MONEY),
        ("ARR", "ARR run-rate (MRR x 12)", '=IF(BizType="saas",ROUND({MRR}*12,2),0)', S_MONEY),
        ("Survives", "Cash stays above zero", '=IF({MinCash}>=0,"yes","no")', S_DEFAULT),
    ]
    refs: Dict[str, str] = {}
    r = 4
    for key, label, _, _ in rows:
        refs[key] = f"$B${r}"
        r += 1 if key not in ("ChurnMult", "ChurnAdj", "Payback") else 2
    r = 4
    for key, label, formula, style in rows:
        sh.set(f"A{r}", label, S_BOLD if key in ("Contrib", "CAC", "LTV", "EndCash", "MinCash", "Runway") else S_DEFAULT)
        sh.set(f"B{r}", formula.format(**refs) if "{" in formula else formula, style)
        r += 1 if key not in ("ChurnMult", "ChurnAdj", "Payback") else 2
    assert r <= first - 1, "summary block overlaps the monthly table"

    headers = ["Month", "Customers at start", "Churned", "New", "Active", "Revenue", "Variable costs", "Gross profit",
               "Fixed costs", "Acquisition", "Profit before tax", "Tax reserve", "Net cash flow", "Ending cash"]
    for i, h in enumerate(headers):
        sh.set(f"{index_to_col(i + 1)}{first - 1}", h, S_HEADER)
    for k in range(horizon):
        row = first + k
        prev = row - 1
        sh.set(f"A{row}", k + 1, S_INT)
        sh.set(f"B{row}", "=StartCustomers" if k == 0 else f"=E{prev}", S_INT)
        sh.set(f"C{row}", f'=IF(BizType="saas",ROUND(B{row}*{refs["ChurnAdj"]},0),0)', S_INT)
        sh.set(f"D{row}", f"={refs['New']}", S_INT)
        sh.set(f"E{row}", f'=IF(BizType="saas",MAX(0,B{row}-C{row})+D{row},D{row})', S_INT)
        sh.set(f"F{row}", f"={refs['UnitRev']}*E{row}", S_MONEY)
        sh.set(f"G{row}", f"={refs['UnitVar']}*E{row}", S_MONEY)
        sh.set(f"H{row}", f"=F{row}-G{row}", S_MONEY)
        sh.set(f"I{row}", f"={refs['Fixed']}", S_MONEY)
        sh.set(f"J{row}", f"={refs['Acq']}", S_MONEY)
        sh.set(f"K{row}", f"=H{row}-I{row}-J{row}", S_MONEY)
        sh.set(f"L{row}", f"=IF(AND(K{row}>0,TaxRate>0),K{row}*TaxRate,0)", S_MONEY)
        sh.set(f"M{row}", f"=K{row}-L{row}", S_MONEY)
        sh.set(f"N{row}", f"=StartCash+M{row}" if k == 0 else f"=N{prev}+M{row}", S_MONEY)
    return sh, {k: v.replace("$", "") for k, v in refs.items()}


SUMMARY_ROWS = [
    ("Contrib", "Contribution per unit"), ("GM", "Gross margin %"), ("BreakEven", "Break-even customers/units per month"),
    ("CAC", "CAC"), ("LTV", "LTV"), ("LTVCAC", "LTV : CAC"), ("Payback", "CAC payback (months)"),
    ("TotalRev", "Total revenue"), ("TotalNet", "Total net cash flow"), ("EndCash", "Ending cash"),
    ("MinCash", "Lowest cash balance"), ("Runway", "Runway (months)"), ("MRR", "Final-month MRR"),
    ("ARR", "ARR run-rate"), ("Survives", "Cash stays above zero"),
]


def build_model_workbook(inputs: FinancialInputs, title: str = "") -> Tuple[List[_Sheet], Dict[str, Tuple[str, str]]]:
    """The model as sheets of (value or '=formula', style) cells plus defined names."""
    validate_financial_inputs(inputs)
    names: Dict[str, Tuple[str, str]] = {}
    assumptions = _assumptions(inputs, names)
    scen_sheets = []
    scen_refs = {}
    for i, (scen, _) in enumerate(SCENARIOS):
        sh, refs = _scenario(scen, index_to_col(2 + i), assumptions.mult_start, inputs.horizon_months)  # type: ignore[attr-defined]
        scen_sheets.append(sh)
        scen_refs[scen] = refs

    summary = _Sheet("Summary", [38, 18, 18, 18])
    summary.set("A1", title or "IdeaStress financial model", S_TITLE)
    summary.set("A2", f"{inputs.business_type.value} model in {inputs.currency.upper()}, {inputs.horizon_months} months. Edit the yellow cells on Assumptions; everything here recalculates.", S_NOTE)
    order = ["Conservative", "Base", "Optimistic"]
    summary.set("A4", "Metric", S_HEADER)
    for i, scen in enumerate(order):
        summary.set(f"{index_to_col(2 + i)}4", scen, S_HEADER)
    for j, (key, label) in enumerate(SUMMARY_ROWS):
        summary.set(f"A{5 + j}", label, S_BOLD if key in ("EndCash", "MinCash", "Runway") else S_DEFAULT)
        for i, scen in enumerate(order):
            style = S_INT if key == "BreakEven" else S_DEFAULT if key == "Survives" else S_MONEY
            summary.set(f"{index_to_col(2 + i)}{5 + j}", f"={scen}!{scen_refs[scen][key]}", style)

    readme = _Sheet("Read me", [110])
    lines = [
        ("IdeaStress financial model", S_TITLE),
        (f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} by IdeaStress (ideastress export-xlsx).", S_NOTE),
        ("", S_DEFAULT),
        ("How to use it", S_BOLD),
        ("1. Change any yellow cell on the Assumptions sheet. Every scenario sheet and the Summary recalculate.", S_DEFAULT),
        ("2. The scenario multipliers (Assumptions, bottom) scale the inputs for Conservative, Base and Optimistic.", S_DEFAULT),
        ("3. Each scenario sheet shows the drivers, unit economics and a month-by-month cash-flow table.", S_DEFAULT),
        ("", S_DEFAULT),
        ("How it calculates", S_BOLD),
        ("The formulas are the same model as `ideastress analyze`: churn is rounded to whole customers each month, a tax reserve is taken only in profitable months,", S_DEFAULT),
        ("break-even counts customers/units per month needed to cover fixed costs plus acquisition spend, and runway uses the average monthly burn over the horizon.", S_DEFAULT),
        ("Recurring revenue (active customers carried over month to month) applies to business type 'saas'; other types bill each month's new customers.", S_DEFAULT),
        ("", S_DEFAULT),
        ("Limits", S_BOLD),
        ("These are projections of the assumptions, not forecasts. Corporate and sales taxes, depreciation and working capital are not modelled.", S_DEFAULT),
        (f"The monthly table has {inputs.horizon_months} rows. To change the horizon, change horizon_months in the ledger and export again.", S_DEFAULT),
        ("Monte Carlo ranges and the reverse solver are in the IdeaStress report (ideastress analyze), not in this workbook.", S_DEFAULT),
    ]
    for i, (text, style) in enumerate(lines):
        readme.set(f"A{i + 1}", text, style)

    return [summary, assumptions, *scen_sheets, readme], names


def evaluated_workbook(sheets: List[_Sheet], names: Dict[str, Tuple[str, str]]) -> Workbook:
    return Workbook({sh.name: {ref: v for ref, (v, _) in sh.cells.items()} for sh in sheets}, names)


# ---------------------------------------------------------------- xlsx writing

_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="1"><numFmt numFmtId="164" formatCode="0.00%"/></numFmts>
<fonts count="5">
<font><sz val="11"/><name val="Calibri"/></font>
<font><b/><sz val="11"/><name val="Calibri"/></font>
<font><sz val="11"/><color rgb="FF1F4E9E"/><name val="Calibri"/></font>
<font><b/><sz val="14"/><name val="Calibri"/></font>
<font><i/><sz val="10"/><color rgb="FF666666"/><name val="Calibri"/></font>
</fonts>
<fills count="4">
<fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFFFF2CC"/><bgColor indexed="64"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFE7E6E6"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="12">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="4" fontId="2" fillId="2" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1"/>
<xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="164" fontId="2" fillId="2" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1"/>
<xf numFmtId="0" fontId="1" fillId="3" borderId="0" xfId="0" applyFont="1" applyFill="1"/>
<xf numFmtId="3" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="3" fontId="2" fillId="2" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1"/>
<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="2" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>
<xf numFmtId="0" fontId="4" fillId="0" borderId="0" xfId="0" applyFont="1"/>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def _num_text(v: float) -> str:
    if float(v).is_integer():
        return str(int(v))
    return repr(float(v))


def _cell_xml(ref: str, value: Any, style: int, cached: Any) -> str:
    s = f' s="{style}"' if style else ""
    if isinstance(value, str) and value.startswith("="):
        f = f"<f>{escape(value[1:])}</f>"
        if isinstance(cached, XlError):
            return f'<c r="{ref}"{s} t="e">{f}<v>{escape(cached)}</v></c>'
        if isinstance(cached, bool):
            return f'<c r="{ref}"{s} t="b">{f}<v>{int(cached)}</v></c>'
        if isinstance(cached, str):
            return f'<c r="{ref}"{s} t="str">{f}<v>{escape(cached)}</v></c>'
        if cached is None:
            return f'<c r="{ref}"{s}>{f}</c>'
        return f'<c r="{ref}"{s}>{f}<v>{_num_text(cached)}</v></c>'
    if value is None or value == "":
        return f'<c r="{ref}"{s}/>' if style else ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}"{s}><v>{_num_text(value)}</v></c>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'


def _sheet_xml(sh: _Sheet, wb: Workbook) -> str:
    from ideastress.reports.xlsx_formula import col_to_index, split_ref

    rows: Dict[int, List[Tuple[int, str]]] = {}
    for ref, (value, style) in sh.cells.items():
        col, row = split_ref(ref)
        cached = wb.value(sh.name, ref) if isinstance(value, str) and value.startswith("=") else None
        xml = _cell_xml(ref, value, style, cached)
        if xml:
            rows.setdefault(row, []).append((col_to_index(col), xml))
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(sh.widths))
    body = "".join(f'<row r="{r}">' + "".join(x for _, x in sorted(cells)) + "</row>" for r, cells in sorted(rows.items()))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<cols>{cols}</cols><sheetData>{body}</sheetData></worksheet>"
    )


def _quote_sheet(name: str) -> str:
    return f"'{name}'" if not name.replace("_", "").isalnum() else name


def write_xlsx(sheets: List[_Sheet], names: Dict[str, Tuple[str, str]]) -> bytes:
    wb = evaluated_workbook(sheets, names)
    sheet_entries = "".join(
        f'<sheet name="{escape(sh.name)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, sh in enumerate(sheets)
    )
    defined = "".join(
        f'<definedName name="{n}">{_quote_sheet(sh)}!${ref.rstrip("0123456789")}${ref[len(ref.rstrip("0123456789")):]}</definedName>'
        for n, (sh, ref) in sorted(names.items())
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheet_entries}</sheets><definedNames>{defined}</definedNames>"
        '<calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>'
    )
    rels = "".join(
        f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
        for i in range(len(sheets))
    )
    rels += f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(len(sheets))
        )
        + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        "</Relationships>"
    )
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<dc:title>IdeaStress financial model</dc:title><dc:creator>IdeaStress</dc:creator>"
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("docProps/core.xml", core)
        z.writestr("xl/workbook.xml", workbook_xml)
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + rels + "</Relationships>")
        z.writestr("xl/styles.xml", _STYLES)
        for i, sh in enumerate(sheets):
            z.writestr(f"xl/worksheets/sheet{i + 1}.xml", _sheet_xml(sh, wb))
    return buf.getvalue()


def export_model_xlsx(inputs: FinancialInputs, title: str = "") -> bytes:
    """Build the formula-driven workbook for these financial inputs and return the .xlsx bytes."""
    sheets, names = build_model_workbook(inputs, title)
    return write_xlsx(sheets, names)


__all__ = ["export_model_xlsx", "build_model_workbook", "evaluated_workbook", "SCENARIOS", "BusinessType"]
