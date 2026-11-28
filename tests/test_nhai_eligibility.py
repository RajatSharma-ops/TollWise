import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from main import app
from src.annual_pass.controller import AnnualPassController, get_annual_pass_controller
from src.annual_pass.dtos import AnnualPassStatus, MatchClassification
from src.annual_pass.models import DatasetMetadata, EligiblePlazaRecord, EligiblePlazasDataset, GeoMatchingConfig
from src.routes.controller import RouteController
from src.routes.dtos import RouteSearchRequest
from src.scripts.update_eligible_plazas import (
    update_eligible_plazas,
    validate_and_deduplicate_records,
)


def _sample_raw_payload():
    return {
        "source_url": "https://rajmargyatra.nhai.gov.in/eligible-toll-plazas",
        "retrieved_at": "2026-11-28T17:50:10.856Z",
        "source_version": "rajmargyatra-web",
        "records": [
            {
                "tollplaza_id": 227,
                "tollplaza_name": "Kherki Daula",
                "location": {"latitude": "28.395604", "longitude": "76.98176"},
                "stretch": "NH-48 Gurgaon-Jaipur",
                "charges": {"singleJourney": "105", "returnJourney": "155", "monthlyPass": "3420"},
            },
            {
                # Duplicate ID should be deduplicated
                "tollplaza_id": 227,
                "tollplaza_name": "Kherki Daula Duplicate",
                "location": {"latitude": "28.395604", "longitude": "76.98176"},
                "stretch": "NH-48",
                "charges": {"singleJourney": "105"},
            },
            {
                "tollplaza_id": 356,
                "tollplaza_name": "Shahjahanpur",
                "location": {"latitude": "27.991", "longitude": "76.441"},
                "stretch": "NH-48",
                "charges": {"singleJourney": "100"},
            },
            {
                # Ambiguous name pair 1
                "tollplaza_id": 501,
                "tollplaza_name": "Ganga Bridge",
                "location": {"latitude": "25.4358", "longitude": "81.8463"},
                "stretch": "NH-19",
                "charges": {"singleJourney": "80"},
            },
            {
                # Ambiguous name pair 2
                "tollplaza_id": 502,
                "tollplaza_name": "Ganga Bridge",
                "location": {"latitude": "26.4499", "longitude": "80.3319"},
                "stretch": "NH-27",
                "charges": {"singleJourney": "90"},
            },
            {
                # Invalid record (missing coordinates) -> should be skipped
                "tollplaza_id": 999,
                "tollplaza_name": "Broken Plaza",
                "location": {},
            },
            {
                # Invalid record (missing id) -> should be skipped
                "tollplaza_name": "No ID Plaza",
                "location": {"latitude": "28.0", "longitude": "77.0"},
            },
        ],
    }


def _write_test_dataset(path: Path) -> None:
    records, _ = validate_and_deduplicate_records(_sample_raw_payload()["records"])
    ds = EligiblePlazasDataset(
        metadata=DatasetMetadata(
            source_url="https://rajmargyatra.nhai.gov.in/eligible-toll-plazas",
            retrieved_at="2026-11-28T17:50:10.856Z",
            total_unique_records=len(records),
            source_version="rajmargyatra-web",
        ),
        records=records,
    )
    path.write_text(ds.model_dump_json(indent=2), encoding="utf-8")


class TestIngestionScript(unittest.TestCase):
    def test_fetch_deduplication_and_validation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "eligible_toll_plazas.json"
            with patch(
                "src.scripts.update_eligible_plazas.fetch_raw_rajmargyatra_payload",
                return_value=_sample_raw_payload(),
            ):
                dataset = update_eligible_plazas(output_path=out_path)

            self.assertTrue(out_path.is_file())
            self.assertEqual(dataset.metadata.total_unique_records, 4)
            ids = [r.tollplaza_id for r in dataset.records]
            self.assertEqual(ids, [227, 356, 501, 502])
            self.assertEqual(dataset.records[0].nh_number, "NH48")

    def test_failed_download_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "eligible_toll_plazas.json"
            out_path.write_text('{"sentinel": "keep_me"}', encoding="utf-8")

            with patch(
                "src.scripts.update_eligible_plazas.fetch_raw_rajmargyatra_payload",
                side_effect=RuntimeError("Network error"),
            ):
                with self.assertRaises(RuntimeError):
                    update_eligible_plazas(output_path=out_path)

            self.assertEqual(out_path.read_text(encoding="utf-8"), '{"sentinel": "keep_me"}')

    def test_all_invalid_records_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "eligible_toll_plazas.json"
            out_path.write_text('{"sentinel": "keep_me"}', encoding="utf-8")

            bad_payload = {
                "source_url": "https://rajmargyatra.nhai.gov.in/eligible-toll-plazas",
                "retrieved_at": "2026-11-28T17:50:10.856Z",
                "records": [{"tollplaza_name": "Missing ID and coords"}],
            }
            with patch(
                "src.scripts.update_eligible_plazas.fetch_raw_rajmargyatra_payload",
                return_value=bad_payload,
            ):
                with self.assertRaises(ValueError):
                    update_eligible_plazas(output_path=out_path)

            self.assertEqual(out_path.read_text(encoding="utf-8"), '{"sentinel": "keep_me"}')

    def test_atomic_replacement_succeeds_and_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "eligible_toll_plazas.json"
            out_path.write_text('{"old": true}', encoding="utf-8")

            with patch(
                "src.scripts.update_eligible_plazas.fetch_raw_rajmargyatra_payload",
                return_value=_sample_raw_payload(),
            ):
                update_eligible_plazas(output_path=out_path)

            files = list(Path(tmpdir).iterdir())
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].name, "eligible_toll_plazas.json")
            parsed = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["metadata"]["total_unique_records"], 4)


class TestAnnualPassMatchingAndCalculation(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.dataset_path = Path(self.tmpdir.name) / "eligible_toll_plazas.json"
        _write_test_dataset(self.dataset_path)
        self.controller = AnnualPassController(dataset_path=self.dataset_path, auto_load=True)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_exact_plaza_id_match(self):
        res = self.controller.evaluate_toll(
            plaza_name="Some Different Name",
            normal_fee=105.0,
            has_annual_pass=True,
            plaza_id=227,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.COVERED)
        self.assertEqual(res.payable_fee, 0.0)

    def test_normalized_name_match(self):
        res = self.controller.evaluate_toll(
            plaza_name="Kherki Daula Toll Plaza",
            normal_fee=105.0,
            has_annual_pass=True,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.COVERED)
        self.assertEqual(res.payable_fee, 0.0)

    def test_ambiguous_match_is_unknown_and_not_waived(self):
        res = self.controller.evaluate_toll(
            plaza_name="Ganga Bridge Toll Plaza",
            normal_fee=80.0,
            has_annual_pass=True,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.UNKNOWN)
        self.assertEqual(res.payable_fee, 80.0)

    def test_ambiguous_match_disambiguated_by_highway(self):
        res = self.controller.evaluate_toll(
            plaza_name="Ganga Bridge Toll Plaza",
            normal_fee=80.0,
            has_annual_pass=True,
            nh_number="NH-19",
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.COVERED)
        self.assertEqual(res.payable_fee, 0.0)

    def test_ambiguous_match_disambiguated_by_geo(self):
        res = self.controller.evaluate_toll(
            plaza_name="Ganga Bridge Toll Plaza",
            normal_fee=90.0,
            has_annual_pass=True,
            latitude=26.450,
            longitude=80.332,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.COVERED)
        self.assertEqual(res.payable_fee, 0.0)

    def test_ineligible_plaza_retains_tollguru_cost(self):
        res = self.controller.evaluate_toll(
            plaza_name="Yamuna Expressway Agra Toll Plaza",
            normal_fee=120.0,
            has_annual_pass=True,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.NOT_COVERED)
        self.assertEqual(res.payable_fee, 120.0)

    def test_unknown_plaza_name_never_waives_fee(self):
        res = self.controller.evaluate_toll(
            plaza_name="Unknown Toll Plaza",
            normal_fee=75.0,
            has_annual_pass=True,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.UNKNOWN)
        self.assertEqual(res.payable_fee, 75.0)

    def test_no_annual_pass_retains_all_fees(self):
        res = self.controller.evaluate_toll(
            plaza_name="Kherki Daula Toll Plaza",
            normal_fee=105.0,
            has_annual_pass=False,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.NOT_COVERED)
        self.assertEqual(res.payable_fee, 105.0)

    def test_missing_local_dataset_reports_unavailable_and_never_waives(self):
        missing_ctrl = AnnualPassController(
            dataset_path=Path(self.tmpdir.name) / "does_not_exist.json",
            auto_load=True,
        )
        self.assertFalse(missing_ctrl._dataset_loaded)
        self.assertIsNotNone(missing_ctrl._dataset_error)
        res = missing_ctrl.evaluate_toll(
            plaza_name="Kherki Daula",
            normal_fee=105.0,
            has_annual_pass=True,
        )
        self.assertEqual(res.annual_pass_status, AnnualPassStatus.UNKNOWN)
        self.assertEqual(res.payable_fee, 105.0)

    def test_geo_match_resolves_different_tollguru_and_nhai_names(self):
        # "Main Toll Plaza (Hilalpur)" vs "Kherki Daula" by coordinate proximity
        match = self.controller._resolve_plaza_match(
            plaza_name="Main Toll Plaza (Kherki)",
            latitude=28.3960,
            longitude=76.9820,
        )
        self.assertEqual(match.classification, MatchClassification.GEO_MATCH)
        self.assertIsNotNone(match.matched_record)
        self.assertEqual(match.matched_record.tollplaza_id, 227)
        self.assertLess(match.distance_km, 0.2)

        eval_res = self.controller.evaluate_toll(
            plaza_name="Main Toll Plaza (Kherki)",
            normal_fee=135.0,
            has_annual_pass=True,
            latitude=28.3960,
            longitude=76.9820,
        )
        self.assertEqual(eval_res.annual_pass_status, AnnualPassStatus.COVERED)
        self.assertEqual(eval_res.payable_fee, 0.0)

    def test_geo_ambiguous_close_plazas_never_waive_without_evidence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "close.json"
            ds = EligiblePlazasDataset(
                metadata=DatasetMetadata(
                    source_url="https://rajmargyatra.nhai.gov.in/eligible-toll-plazas",
                    retrieved_at="2026-11-28T17:50:10.856Z",
                    total_unique_records=2,
                ),
                records=[
                    EligiblePlazaRecord(
                        tollplaza_id=1,
                        plaza_name="North Gate",
                        normalized_name="north",
                        latitude=28.5000,
                        longitude=77.1000,
                    ),
                    EligiblePlazaRecord(
                        tollplaza_id=2,
                        plaza_name="South Gate",
                        normalized_name="south",
                        latitude=28.5020,
                        longitude=77.1010,
                    ),
                ],
            )
            p.write_text(ds.model_dump_json(), encoding="utf-8")
            ctrl = AnnualPassController(dataset_path=p, auto_load=True)

            # Point equidistant between North Gate and South Gate with unrelated name
            match = ctrl._resolve_plaza_match(
                plaza_name="Expressway Barrier",
                latitude=28.5010,
                longitude=77.1005,
            )
            self.assertEqual(match.classification, MatchClassification.AMBIGUOUS_MATCH)

            eval_res = ctrl.evaluate_toll(
                plaza_name="Expressway Barrier",
                normal_fee=200.0,
                has_annual_pass=True,
                latitude=28.5010,
                longitude=77.1005,
            )
            self.assertEqual(eval_res.annual_pass_status, AnnualPassStatus.UNKNOWN)
            self.assertEqual(eval_res.payable_fee, 200.0)

    def test_geo_far_away_coordinates_return_no_match_even_if_similar_name(self):
        # 500+ km away from Kherki Daula -> must NOT match
        match = self.controller._resolve_plaza_match(
            plaza_name="Kherki Daula",
            latitude=19.0760,
            longitude=72.8777,
        )
        self.assertEqual(match.classification, MatchClassification.NO_MATCH)

        eval_res = self.controller.evaluate_toll(
            plaza_name="Kherki Daula",
            normal_fee=105.0,
            has_annual_pass=True,
            latitude=19.0760,
            longitude=72.8777,
        )
        self.assertEqual(eval_res.annual_pass_status, AnnualPassStatus.NOT_COVERED)
        self.assertEqual(eval_res.payable_fee, 105.0)

    def test_closed_loop_start_coordinates_parsed_from_tollguru(self):
        mock_tg = AsyncMock()
        route_ctrl = RouteController(tollguru_client=mock_tg, annual_pass_controller=self.controller)
        raw_routes = route_ctrl._parse_tollguru_response(
            {
                "routes": [
                    {
                        "summary": {"name": "Delhi Mumbai Expressway", "distance": {"value": 200000}, "duration": {"value": 7200}},
                        "tolls": [
                            {
                                "start": {"name": "Main Toll Plaza (Kherki)", "lat": 28.3958, "lng": 76.9818},
                                "end": {"name": "Exit Plaza", "lat": 28.1994, "lng": 77.1340},
                                "tagCost": 480.0,
                            }
                        ],
                    }
                ]
            }
        )
        self.assertEqual(len(raw_routes[0].tolls), 1)
        self.assertAlmostEqual(raw_routes[0].tolls[0].latitude, 28.3958)
        self.assertAlmostEqual(raw_routes[0].tolls[0].longitude, 76.9818)


class TestRouteSearchAndMiddleware(unittest.IsolatedAsyncioTestCase):
    async def test_route_search_uses_in_memory_data_without_file_or_network(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dataset_path = Path(tmpdir) / "eligible_toll_plazas.json"
            _write_test_dataset(dataset_path)
            ap_ctrl = AnnualPassController(dataset_path=dataset_path, auto_load=True)

            # Delete file after startup load to prove route search uses in-memory cache only
            dataset_path.unlink()

            mock_tollguru_response = {
                "routes": [
                    {
                        "summary": {"name": "NH48", "distance": {"value": 250000}, "duration": {"value": 14400}},
                        "tolls": [
                            {"name": "Kherki Daula Toll Plaza", "tagCost": 100},
                            {"name": "Shahjahanpur Fee Plaza", "tagCost": 80},
                            {"name": "State Expressway Plaza", "tagCost": 120},
                            {"name": "Ganga Bridge Toll Plaza", "tagCost": 60},
                        ],
                    }
                ]
            }
            mock_tg = AsyncMock()
            mock_tg.get_routes_and_tolls.return_value = mock_tollguru_response

            route_ctrl = RouteController(tollguru_client=mock_tg, annual_pass_controller=ap_ctrl)
            resp = await route_ctrl.search_routes(
                RouteSearchRequest(origin="Delhi", destination="Jaipur", annual_pass=True)
            )

            self.assertEqual(resp.routes_count, 1)
            route = resp.routes[0]
            self.assertEqual(route.normal_toll, 360.0)
            self.assertEqual(route.annual_pass_covered_amount, 180.0)
            self.assertEqual(route.payable_toll, 180.0)
            self.assertEqual(route.annual_pass_savings, 180.0)
            self.assertEqual(route.tolls[0].annual_pass_status, AnnualPassStatus.COVERED)
            self.assertEqual(route.tolls[1].annual_pass_status, AnnualPassStatus.COVERED)
            self.assertEqual(route.tolls[2].annual_pass_status, AnnualPassStatus.NOT_COVERED)
            self.assertEqual(route.tolls[3].annual_pass_status, AnnualPassStatus.UNKNOWN)

    def test_startup_status_and_correlation_id_middleware(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dataset_path = Path(tmpdir) / "eligible_toll_plazas.json"
            _write_test_dataset(dataset_path)
            shared = get_annual_pass_controller()
            original_path = shared.dataset_path
            shared.dataset_path = dataset_path
            try:
                with TestClient(app) as client:
                    resp = client.get("/annual-pass/status")
                    self.assertEqual(resp.status_code, 200)
                    self.assertIn("X-Correlation-ID", resp.headers)
                    data = resp.json()
                    self.assertTrue(data["dataset_loaded"])
                    self.assertEqual(data["eligible_plazas_count"], 4)

                    # Missing dataset case
                    shared.dataset_path = Path(tmpdir) / "missing.json"
                    shared.load_dataset()
                    resp_missing = client.get("/annual-pass/status")
                    self.assertEqual(resp_missing.status_code, 200)
                    self.assertFalse(resp_missing.json()["dataset_loaded"])
            finally:
                shared.dataset_path = original_path


if __name__ == "__main__":
    unittest.main()
