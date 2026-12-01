"""Reports and model serialization must work on pydantic 2 (the version pip installs by default)."""

import json
import unittest
import warnings
from decimal import Decimal

from pydantic import BaseModel

from ideastress._compat import model_to_dict, model_to_json
from ideastress.reports.renderer import render_json


class _Sample(BaseModel):
    name: str
    price: Decimal


class TestPydanticCompat(unittest.TestCase):
    def test_render_json_returns_indented_json(self) -> None:
        out = render_json(_Sample(name="pro plan", price=Decimal("29.00")))
        self.assertEqual(json.loads(out)["name"], "pro plan")
        self.assertIn("\n  ", out, "render_json should pretty-print with a 2-space indent")

    def test_decimal_is_written_as_a_number_on_every_pydantic_version(self) -> None:
        out = json.loads(model_to_json(_Sample(name="cac", price=Decimal("445.00"))))
        self.assertEqual(out["price"], 445.0)
        self.assertIsInstance(out["price"], float)

    def test_helpers_use_the_installed_pydantic_api_without_deprecation_warnings(self) -> None:
        sample = _Sample(name="x", price=Decimal("1.50"))
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            self.assertEqual(json.loads(model_to_json(sample))["name"], "x")
            self.assertEqual(model_to_dict(sample)["price"], Decimal("1.50"))
            render_json(sample)


if __name__ == "__main__":
    unittest.main()
