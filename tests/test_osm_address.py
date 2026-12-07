import json
import io
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from app.osm_address import LocalAddressIndex, _remote_total, field_suggestions, human_bytes, unique_candidate
from app.settings_store import (
    DEFAULT_OSM_READ_TIMEOUT_SECONDS,
    DEFAULT_OSM_FILTER_TIMEOUT_SECONDS,
    DEFAULT_OSM_EXPORT_IDLE_TIMEOUT_SECONDS,
    MAX_OSM_FILTER_TIMEOUT_SECONDS,
    MAX_OSM_EXPORT_IDLE_TIMEOUT_SECONDS,
    MIN_OSM_FILTER_TIMEOUT_SECONDS,
    MIN_OSM_EXPORT_IDLE_TIMEOUT_SECONDS,
    SettingsStore,
)
from app.osm_address_build import _osm_export_idle_timeout


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class OsmAddressTests(unittest.TestCase):
    @staticmethod
    def _feature(number: int, *, feature_id=None, street="Teststraße", lat=None, lon="6.7"):
        feature = {
            "type": "Feature",
            "properties": {"addr:street": street, "addr:housenumber": str(number), "addr:postcode": "47137", "addr:city": "Duisburg"},
            "geometry": {"type": "Point", "coordinates": [lon, lat if lat is not None else f"51.{number:04d}"]},
        }
        if feature_id is not None:
            feature["id"] = feature_id
        return json.dumps(feature)

    def test_local_sqlite_index_finds_normalized_address(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            with index._db() as db:
                db.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("Musterstraße", "12", "12345", "Musterstadt", "DE", "NRW", "51.0", "6.0", "node", "123", "musterstrasse 12 12345 musterstadt de"),
                )
            result = index.search("Musterstr. 12 12345", country_code="de")
            self.assertEqual(1, len(result))
            self.assertEqual("Musterstraße 12", result[0]["street"])
            self.assertEqual("12345", result[0]["postal"])
            self.assertEqual("Musterstadt", result[0]["city"])
            self.assertEqual("DE", result[0]["country"])

    def test_search_does_not_use_network_without_local_index(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual([], LocalAddressIndex(Path(root)).search("Musterstraße 12"))

    def test_index_diagnostics_report_contents_and_use_read_only_database_access(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            report = index.diagnostics()
            self.assertFalse(report["ready"])
            self.assertEqual("no_index", report["error"])

            with index._db() as db:
                db.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("Teststraße", "12", "47137", "Duisburg", "DE", "NRW", "51.4", "6.7", "node", "1", "teststrasse 12 duisburg"),
                )
                db.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("Beispielweg", "3", "", "Duisburg", "DE", "NRW", "51.4", "6.7", "node", "2", "beispielweg 3 duisburg"),
                )

            report = index.diagnostics()
            self.assertTrue(report["ready"])
            self.assertEqual("ok", report["integrity"])
            self.assertEqual((2, 1, 1), (report["count"], report["cities"], report["postcodes"]))
            self.assertEqual(0, report["missing_city"])
            self.assertEqual(1, report["missing_postal"])
            self.assertEqual([], report["missing_indexes"])
            self.assertEqual(2, len(report["samples"]))
            with self.assertRaises(sqlite3.OperationalError):
                with sqlite3.connect(index.db_path.as_uri() + "?mode=ro", uri=True) as db:
                    db.execute("DELETE FROM address")

    def test_index_diagnostics_rejects_missing_search_column_without_rewriting(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.db_path.parent.mkdir(parents=True)
            with sqlite3.connect(index.db_path) as db:
                db.executescript(
                    "CREATE TABLE address (street TEXT, house_number TEXT, postal TEXT,"
                    " city TEXT, country TEXT, state TEXT, lat TEXT, lon TEXT,"
                    " osm_type TEXT, osm_id TEXT);"
                    "INSERT INTO address VALUES ('Example', '1', '12345', 'Test City', 'DE',"
                    " '', '', '', 'node', '1');"
                )
                index._create_search_indexes(db)
            before = index.db_path.read_bytes()
            report = index.diagnostics()
            self.assertFalse(report["ready"])
            self.assertEqual("incomplete_schema", report["error"])
            self.assertEqual(["normalized"], report["missing_columns"])
            self.assertEqual(before, index.db_path.read_bytes())

    def test_index_status_does_not_create_missing_addresses_or_search_indexes(self):
        from contextlib import closing

        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.db_path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(index.db_path)) as db:
                db.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
                db.commit()
            before = index.db_path.read_bytes()
            self.assertFalse(index.status()["ready"])
            self.assertEqual("missing_address_table", index.diagnostics()["error"])
            self.assertEqual(before, index.db_path.read_bytes())
            with closing(index._db()) as db:
                self.assertEqual("empty_index", index.diagnostics()["error"])
                db.execute("DROP INDEX address_city")
                db.commit()
            before = index.db_path.read_bytes()
            index.status()
            report = index.diagnostics()
            self.assertEqual("missing_search_indexes", report["error"])
            self.assertEqual(["address_city"], report["missing_indexes"])
            self.assertEqual(before, index.db_path.read_bytes())

    def test_index_diagnostics_rejects_incompatible_search_index_definitions(self):
        from contextlib import closing

        cases = (
            ("address_city", "CREATE INDEX address_city ON address(street COLLATE NOCASE)"),
            ("address_city", "CREATE INDEX address_city ON address(city)"),
            ("address_street", "CREATE INDEX address_street ON address(street COLLATE NOCASE) WHERE city <> ''"),
            ("address_postal", "CREATE INDEX address_postal ON address(lower(postal))"),
        )
        for name, ddl in cases:
            with self.subTest(ddl=ddl), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(Path(root))
                with closing(index._db()) as db:
                    db.execute(
                        "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        ("Example", "1", "12345", "City", "DE", "", "", "", "node", "1", "example"),
                    )
                    db.execute("DROP INDEX address_city")
                    db.execute("CREATE INDEX address_city ON address(city COLLATE nocase)")
                    db.commit()
                    self.assertTrue(index.diagnostics()["ready"])
                    db.execute("DROP INDEX " + name)
                    db.execute(ddl)
                    db.commit()
                before = index.db_path.read_bytes()
                report = index.diagnostics()
                self.assertFalse(report["ready"])
                self.assertEqual("invalid_search_indexes", report["error"])
                self.assertEqual([name], report["invalid_indexes"])
                self.assertEqual([], report["missing_indexes"])
                self.assertEqual(before, index.db_path.read_bytes())

    def test_index_status_clears_stale_readiness_when_database_is_missing(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            for state in ("ready", "indexing", "downloading"):
                with self.subTest(state=state):
                    index._write_status(ready=True, count=42, state=state)
                    report = index.status()
                    self.assertFalse(report["ready"])
                    self.assertEqual(0, report["count"])
                    self.assertEqual(state, report["state"])
                    self.assertFalse(index.db_path.exists())

    def test_index_status_preserves_cached_live_count_during_active_build(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.db_path.parent.mkdir(parents=True)
            index.db_path.touch()
            index._write_status(ready=True, count=42, state="indexing")
            with patch.object(index, "_open_readonly_db", side_effect=AssertionError("unexpected scan")):
                report = index.status()
            self.assertTrue(report["ready"])
            self.assertEqual(42, report["count"])

    def test_index_diagnostics_uses_one_snapshot_during_concurrent_publication(self):
        from contextlib import closing

        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            with closing(index._db()) as writer:
                writer.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("Old", "1", "12345", "Old City", "DE", "", "", "", "node", "1", "old"),
                )
                writer.commit()
                open_readonly = index._open_readonly_db
                published = []

                def open_reader():
                    db = open_readonly()

                    def publish_before_samples(sql):
                        if sql.startswith("SELECT street, house_number") and not published:
                            writer.execute("DELETE FROM address")
                            writer.commit()
                            published.append(True)

                    db.set_trace_callback(publish_before_samples)
                    return db

                with patch.object(index, "_open_readonly_db", side_effect=open_reader):
                    report = index.diagnostics()
                self.assertEqual([True], published)
                self.assertEqual(1, report["count"])
                self.assertEqual(["Old"], [item["street"] for item in report["samples"]])
                self.assertEqual(0, index.diagnostics()["count"])

    def test_search_tolerates_missing_city_on_osm_address(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            with index._db() as db:
                db.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("Beispielstraße", "27", "12345", "", "DE", "NRW", "", "", "node", "27", "beispielstrasse 27 12345 de"),
                )
            result = index.search("Musterstadt 12345 Beispielstr. 27", country_code="de")
            self.assertEqual(1, len(result))
            self.assertEqual("Beispielstraße 27", result[0]["street"])
            self.assertEqual("fallback", result[0]["match_quality"])
            self.assertIsNone(unique_candidate(result))

    def test_unique_requires_one_complete_candidate(self):
        candidate = {"street": "A 1", "postal": "12345", "city": "Ort", "country": "DE"}
        self.assertEqual(candidate, unique_candidate([candidate]))
        self.assertEqual(candidate, unique_candidate([candidate, dict(candidate)]))
        self.assertEqual(
            candidate,
            unique_candidate([{**candidate, "match_quality": "fallback"}, candidate]),
        )
        self.assertIsNone(unique_candidate([candidate, {**candidate, "city": "Anderer Ort"}]))
        self.assertIsNone(unique_candidate([{"street": "A 1", "city": ""}]))

    def test_ambiguous_results_only_suggest_the_requested_field(self):
        candidates = [
            {"street": "Weserstraße 27", "postal": "47137", "city": "Duisburg"},
            {"street": "Weserstraße 29", "postal": "47137", "city": "Duisburg"},
            {"street": "Weserstraße 27", "postal": "28199", "city": "Bremen"},
        ]
        self.assertEqual(
            [{"field": "city", "value": "Duisburg"}, {"field": "city", "value": "Bremen"}],
            field_suggestions(candidates, "city"),
        )
        self.assertEqual(
            [
                {"field": "postal", "value": "47137", "fills": {"city": "Duisburg"}},
                {"field": "postal", "value": "28199", "fills": {"city": "Bremen"}},
            ],
            field_suggestions(candidates, "postal"),
        )
        self.assertEqual([], field_suggestions(candidates, "country"))

    def test_postcode_suggestion_does_not_fill_ambiguous_city(self):
        candidates = [
            {"street": "A 1", "postal": "12345", "city": "Ort A"},
            {"street": "B 2", "postal": "12345", "city": "Ort B"},
        ]
        self.assertEqual(
            [{"field": "postal", "value": "12345"}],
            field_suggestions(candidates, "postal"),
        )

    def test_human_bytes_formats_download_sizes(self):
        self.assertEqual("1.0 MiB", human_bytes(1024 * 1024))
        self.assertEqual("1.5 GiB", human_bytes(int(1.5 * 1024**3)))
        self.assertEqual("unbekannt", human_bytes(0))

    def test_status_calculates_download_progress(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True, exist_ok=True)
            index.status_path.write_text(json.dumps({"state": "downloading", "downloaded_bytes": 25, "expected_bytes": 100}), encoding="utf-8")
            status = index.status()
            self.assertEqual(25.0, status["progress_percent"])
            self.assertEqual(25, status["downloaded_bytes"])
            self.assertEqual(100, status["expected_bytes"])
            self.assertEqual(str(Path(root).resolve()), status["document_root"])
            self.assertEqual(str(index.db_path), status["database_path"])

    def test_remote_total_prefers_content_range_for_resume(self):
        self.assertEqual(1000, _remote_total(_Headers({"Content-Range": "bytes 250-499/1000", "Content-Length": "250"}), 250))
        self.assertEqual(1000, _remote_total(_Headers({"Content-Length": "750"}), 250))
        self.assertEqual(750, _remote_total(_Headers({"Content-Length": "750"}), 0))

    def test_partial_download_state_is_visible_as_resume_progress(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True, exist_ok=True)
            partial = index.data_dir / "germany-latest.osm.pbf.part"
            partial.write_bytes(b"x" * 50)
            index.status_path.write_text(json.dumps({"state": "retrying", "downloaded_bytes": partial.stat().st_size, "expected_bytes": 100}), encoding="utf-8")
            status = index.status()
            self.assertEqual("retrying", status["state"])
            self.assertEqual(50.0, status["progress_percent"])

    def test_osm_timeout_uses_default_and_persisted_value_wins(self):
        with tempfile.TemporaryDirectory() as root:
            store = SettingsStore(root)
            self.assertEqual(
                DEFAULT_OSM_READ_TIMEOUT_SECONDS,
                store.settings()["integrations"]["osm_download_read_timeout_seconds"],
            )
            store.save({"integrations": {"osm_download_read_timeout_seconds": 900}}, "osm-test-admin")
            self.assertEqual(
                900,
                store.settings()["integrations"]["osm_download_read_timeout_seconds"],
            )

    def test_osm_filter_timeout_uses_default_and_persists(self):
        with tempfile.TemporaryDirectory() as root:
            store = SettingsStore(root)
            self.assertEqual(
                DEFAULT_OSM_FILTER_TIMEOUT_SECONDS,
                store.settings()["integrations"]["osm_filter_timeout_seconds"],
            )
            store.save({"integrations": {"osm_filter_timeout_seconds": 7200}}, "osm-test-admin")
            self.assertEqual(
                7200,
                store.settings()["integrations"]["osm_filter_timeout_seconds"],
            )

    def test_osm_export_idle_timeout_uses_default_and_persists(self):
        with tempfile.TemporaryDirectory() as root:
            store = SettingsStore(root)
            self.assertEqual(
                DEFAULT_OSM_EXPORT_IDLE_TIMEOUT_SECONDS,
                store.settings()["integrations"]["osm_export_idle_timeout_seconds"],
            )
            store.save({"integrations": {"osm_export_idle_timeout_seconds": 2400}}, "osm-test-admin")
            self.assertEqual(
                2400,
                store.settings()["integrations"]["osm_export_idle_timeout_seconds"],
            )

    def test_download_uses_persisted_osm_read_timeout(self):
        with tempfile.TemporaryDirectory() as root:
            timeout = 420
            SettingsStore(root).save(
                {"integrations": {"osm_download_read_timeout_seconds": timeout}},
                "osm-test-admin",
            )
            index = LocalAddressIndex(Path(root))
            response = MagicMock()
            response.__enter__.return_value = response
            response.__exit__.return_value = False
            response.status = 200
            response.getcode.return_value = 200
            response.headers = {"Content-Length": "2048"}
            response.read.side_effect = [b"x" * 2048, b""]

            with patch.object(
                index, "region_info", return_value={"bytes": 2048, "last_modified": ""},
            ), patch(
                "app.osm_address_storage._open_geofabrik", return_value=response,
            ) as open_source:
                target = index.download_region("germany")

            self.assertEqual(2048, target.stat().st_size)
            self.assertEqual(timeout, open_source.call_args.kwargs["timeout"])

    def test_persisted_zero_download_limit_blocks_network_and_preserves_partial_files(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            "SIMPLEOFFICE_OSM_MAX_DOWNLOAD_GIB": "8",
            "SIMPLEOFFICE_OSM_DOWNLOAD_RETRIES": "10",
        }):
            SettingsStore(root).save(
                {"integrations": {
                    "osm_max_download_gib": 0,
                    "osm_download_retries": 2,
                }},
                "osm-admin",
            )
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            partial = index.data_dir / "germany-latest.osm.pbf.part"
            partial.write_bytes(b"preserve interrupted download")
            with patch.object(index, "region_info") as region_info, patch(
                "app.osm_address_storage._open_geofabrik",
            ) as open_source:
                with self.assertRaisesRegex(ValueError, "downloads are disabled"):
                    index.download_region("germany")
            region_info.assert_not_called()
            open_source.assert_not_called()
            self.assertEqual(b"preserve interrupted download", partial.read_bytes())

    def test_download_limit_checks_remote_size_before_opening_source(self):
        with tempfile.TemporaryDirectory() as root:
            SettingsStore(root).save(
                {"integrations": {"osm_max_download_gib": 1}}, "osm-admin",
            )
            index = LocalAddressIndex(Path(root))
            with patch.object(
                index,
                "region_info",
                return_value={"bytes": 1024**3 + 1, "last_modified": ""},
            ), patch("app.osm_address_storage._open_geofabrik") as open_source:
                with self.assertRaisesRegex(ValueError, "exceeds configured size limit"):
                    index.download_region("germany")
            open_source.assert_not_called()

    def test_download_uses_persisted_retry_limit_instead_of_legacy_environment(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            "SIMPLEOFFICE_OSM_MAX_DOWNLOAD_GIB": "8",
            "SIMPLEOFFICE_OSM_DOWNLOAD_RETRIES": "10",
        }):
            SettingsStore(root).save(
                {"integrations": {
                    "osm_max_download_gib": 1,
                    "osm_download_retries": 2,
                }},
                "osm-admin",
            )
            index = LocalAddressIndex(Path(root))
            with patch.object(
                index,
                "region_info",
                return_value={"bytes": 0, "last_modified": ""},
            ), patch(
                "app.osm_address_storage._open_geofabrik",
                side_effect=OSError("temporary network failure"),
            ) as open_source, patch("app.osm_address_storage.time.sleep") as sleep:
                with self.assertRaisesRegex(OSError, "temporary network failure"):
                    index.download_region("germany")
            self.assertEqual(2, open_source.call_count)
            sleep.assert_called_once_with(1)
            self.assertEqual(2, index.status()["download_attempts"])

    def test_existing_download_can_be_reindexed_without_network(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            source.write_bytes(b"local extract")
            index.status_path.write_text(json.dumps({"source_file": str(source)}), encoding="utf-8")
            self.assertEqual(source.resolve(), index.downloaded_source())
            self.assertTrue(index.needs_reindex())
            self.assertTrue(index.status()["source_available"])

    def test_interrupted_build_is_resumed_even_when_live_index_is_newer(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            source.write_bytes(b"local extract")
            with index._db() as db:
                db.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("Altstraße", "1", "12345", "Ort", "DE", "", "", "", "node", "1", "altstrasse 1 12345 ort de"),
                )
            index._write_status(ready=True, state="error", source_file=str(source))
            index._write_build_status(
                source_fingerprint=index._source_fingerprint(source),
                source_file=str(source),
                build_started_at="2026-08-29T00:00:00Z",
                completed_at="",
            )
            self.assertTrue(index.needs_reindex(source))

    def test_import_over_batch_size_keeps_every_missing_osm_id(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            lines = [self._feature(number) for number in range(2005)]
            with index._db() as db:
                stats = index._import_geojson_lines(db, lines, batch_size=2000)
                stored = db.execute("SELECT COUNT(*) FROM address").fetchone()[0]
            self.assertEqual(2005, stats["processed"])
            self.assertEqual(2005, stats["inserted"])
            self.assertEqual(2005, stats["stored"])
            self.assertEqual(2005, stored)

    def test_import_reports_progress_after_each_batch_and_at_completion(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root)); reports = []
            with index._db() as db:
                stats = index._import_geojson_lines(
                    db,
                    [self._feature(number) for number in range(5)],
                    batch_size=2,
                    progress=reports.append,
                )
            self.assertEqual([2, 4, 5], [row["processed"] for row in reports])
            self.assertEqual(5, reports[-1]["stored"])
            self.assertEqual(stats, reports[-1])

    def test_resumable_import_commits_batches_and_skips_confirmed_prefix(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            fingerprint = "same-download"
            with index._open_db(index.staging_db_path, staging=True) as db:
                first = index._import_geojson_lines_resumable(
                    db,
                    [self._feature(number) for number in range(3)],
                    fingerprint,
                    batch_size=2,
                )
            self.assertEqual(3, first["processed"])
            self.assertEqual(3, first["stored"])

            # osmium starts its deterministic stream at the beginning again.
            # Only records after the transactionally confirmed prefix are new.
            with index._open_db(index.staging_db_path, staging=True) as db:
                resumed = index._import_geojson_lines_resumable(
                    db,
                    [self._feature(number) for number in range(5)],
                    fingerprint,
                    batch_size=2,
                )
            self.assertEqual(5, resumed["processed"])
            self.assertEqual(5, resumed["inserted"])
            self.assertEqual(0, resumed["duplicates"])
            self.assertEqual(5, resumed["stored"])

    def test_resumable_import_counts_full_table_only_once_at_completion(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            statements = []
            with index._open_db(index.staging_db_path, staging=True) as db:
                db.set_trace_callback(statements.append)
                stats = index._import_geojson_lines_resumable(
                    db,
                    [self._feature(number) for number in range(5005)],
                    "same-download",
                    batch_size=1000,
                )
            count_queries = [
                statement for statement in statements
                if "SELECT COUNT(*) FROM ADDRESS" in statement.upper()
            ]
            self.assertEqual(5005, stats["stored"])
            self.assertEqual(1, len(count_queries))

    def test_resumable_import_discards_checkpoint_for_changed_download(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            with index._open_db(index.staging_db_path, staging=True) as db:
                index._import_geojson_lines_resumable(
                    db, [self._feature(1)], "old-download", batch_size=1
                )
            with index._open_db(index.staging_db_path, staging=True) as db:
                rebuilt = index._import_geojson_lines_resumable(
                    db, [self._feature(9)], "new-download", batch_size=1
                )
                houses = [row[0] for row in db.execute("SELECT house_number FROM address")]
            self.assertEqual(1, rebuilt["processed"])
            self.assertEqual(1, rebuilt["stored"])
            self.assertEqual(["9"], houses)

    def test_resumable_import_rejects_changed_stream_order(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            fingerprint = "same-download"
            with index._open_db(index.staging_db_path, staging=True) as db:
                index._import_geojson_lines_resumable(
                    db,
                    [self._feature(number) for number in range(3)],
                    fingerprint,
                    batch_size=2,
                )
                with self.assertRaisesRegex(RuntimeError, "resume stream changed"):
                    index._import_geojson_lines_resumable(
                        db,
                        [self._feature(1), self._feature(0), self._feature(2)],
                        fingerprint,
                        batch_size=2,
                    )
                self.assertEqual(0, db.execute("SELECT COUNT(*) FROM address").fetchone()[0])

    def test_resumable_import_rejects_stream_shorter_than_checkpoint(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            fingerprint = "same-download"
            with index._open_db(index.staging_db_path, staging=True) as db:
                index._import_geojson_lines_resumable(
                    db,
                    [self._feature(number) for number in range(3)],
                    fingerprint,
                    batch_size=2,
                )
                with self.assertRaisesRegex(RuntimeError, "ended before checkpoint"):
                    index._import_geojson_lines_resumable(
                        db,
                        [self._feature(0), self._feature(1)],
                        fingerprint,
                        batch_size=2,
                    )

    def test_osmium_stderr_uses_file_instead_of_blocking_pipe(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            source.write_bytes(b"extract")
            SettingsStore(root).save(
                {"integrations": {
                    "osm_filter_timeout_seconds": 7200,
                    "osm_export_idle_timeout_seconds": 2400,
                }},
                "osm-test-admin",
            )
            process = Mock()
            process.stdout = io.StringIO(self._feature(27) + "\n")
            process.wait.return_value = 0
            process.poll.return_value = 0
            process.args = ["osmium", "export"]
            export_timeouts = []
            def read_export_timeout(build_root):
                timeout = _osm_export_idle_timeout(build_root)
                export_timeouts.append(timeout)
                return timeout

            with patch.dict(os.environ, {
                "SIMPLEOFFICE_OSM_FILTER_TIMEOUT": "3600",
                "SIMPLEOFFICE_OSM_EXPORT_IDLE_TIMEOUT": "300",
            }), \
                 patch("app.osm_address_build._osm_export_idle_timeout", side_effect=read_export_timeout), \
                 patch("app.osm_address.shutil.which", return_value="/usr/bin/osmium"), \
                 patch("app.osm_address.subprocess.run") as run, \
                 patch("app.osm_address.subprocess.Popen", return_value=process) as popen:
                run.side_effect = lambda command, **_: Path(command[command.index("-o") + 1]).write_bytes(b"filtered")
                stats = index.build(source)
            self.assertEqual(1, stats["stored"])
            self.assertIsNot(subprocess.PIPE, popen.call_args.kwargs["stderr"])
            self.assertTrue(hasattr(popen.call_args.kwargs["stderr"], "write"))
            self.assertIn("--attributes=type,id", popen.call_args.args[0])
            self.assertIn("--remove-tags", run.call_args.args[0])
            self.assertEqual("pbf", run.call_args.args[0][run.call_args.args[0].index("-f") + 1])
            self.assertEqual(7200, run.call_args.kwargs["timeout"])
            self.assertEqual([2400], export_timeouts)

    def test_invalid_legacy_export_idle_timeout_uses_default(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.dict(os.environ, {"SIMPLEOFFICE_OSM_EXPORT_IDLE_TIMEOUT": "invalid"}):
                self.assertEqual(
                    DEFAULT_OSM_EXPORT_IDLE_TIMEOUT_SECONDS,
                    _osm_export_idle_timeout(root),
                )

    def test_city_reindex_filters_and_replaces_only_selected_city(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            source.write_bytes(b"extract")
            with index._db() as db:
                berlin = list(LocalAddressIndex._feature_row(json.loads(self._feature(1))) or ())
                berlin[3] = "Berlin"
                berlin[9] = "berlin-1"
                berlin[10] = "teststrasse 1 47137 berlin de"
                db.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    berlin,
                )
            process = Mock()
            process.stdout = io.StringIO(self._feature(27) + "\n")
            process.wait.return_value = 0
            process.poll.return_value = 0
            process.args = ["osmium", "export"]
            with patch("app.osm_address.shutil.which", return_value="/usr/bin/osmium"), \
                 patch("app.osm_address.subprocess.run") as run, \
                 patch("app.osm_address.subprocess.Popen", return_value=process):
                run.side_effect = lambda command, **_: Path(command[command.index("-o") + 1]).write_bytes(b"filtered")
                stats = index.build(source, city="Duisburg")
            command = run.call_args.args[0]
            self.assertIn("nwr/addr:city=Duisburg", command)
            with index._db() as db:
                cities = [row[0] for row in db.execute("SELECT city FROM address ORDER BY city")]
            self.assertEqual(["Berlin", "Duisburg"], cities)
            self.assertEqual(2, stats["stored"])

    def test_tags_filter_failure_reports_stderr_and_keeps_diagnostic_log(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            source.write_bytes(b"extract")
            failure = subprocess.CalledProcessError(
                2, ["osmium", "tags-filter"], stderr="Can not determine output format"
            )
            with patch("app.osm_address.shutil.which", return_value="/usr/bin/osmium"), \
                 patch("app.osm_address.subprocess.run", side_effect=failure):
                with self.assertRaisesRegex(RuntimeError, "Can not determine output format"):
                    index.build(source)

            self.assertIn("Can not determine output format", index.filter_log_path.read_text())
            checkpoint = index._build_status()
            self.assertFalse(checkpoint["filter_complete"])
            self.assertIn("Can not determine output format", checkpoint["filter_error"])

    def test_failed_export_reuses_filtered_extract_and_resumes_staging_index(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            source.write_bytes(b"extract")
            with index._db() as db:
                db.execute(
                    "INSERT INTO address(street,house_number,postal,city,country,state,lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("Bisherige Straße", "1", "12345", "Ort", "DE", "", "", "", "node", "old", "bisherige strasse 1 12345 ort de"),
                )

            failed = Mock()
            failed.stdout = io.StringIO("\n".join(self._feature(number) for number in range(3)) + "\n")
            failed.wait.return_value = 1
            failed.poll.return_value = 1
            failed.args = ["osmium", "export"]
            completed = Mock()
            completed.stdout = io.StringIO("\n".join(self._feature(number) for number in range(5)) + "\n")
            completed.wait.return_value = 0
            completed.poll.return_value = 0
            completed.args = ["osmium", "export"]

            with patch("app.osm_address.shutil.which", return_value="/usr/bin/osmium"), patch("app.osm_address.subprocess.run") as run, patch("app.osm_address.subprocess.Popen", side_effect=[failed, completed]):
                run.side_effect = lambda command, **_: Path(command[command.index("-o") + 1]).write_bytes(b"filtered")
                with self.assertRaisesRegex(RuntimeError, "osmium export failed"):
                    index.build(source)
                self.assertTrue(index.filtered_path.is_file())
                with index._open_db(index.staging_db_path, staging=True) as db:
                    self.assertEqual(3, db.execute("SELECT COUNT(*) FROM address").fetchone()[0])
                with index._db() as db:
                    self.assertEqual(
                        "Bisherige Straße",
                        db.execute("SELECT street FROM address").fetchone()[0],
                    )

                stats = index.build(source)

            self.assertEqual(1, run.call_count, "persistent filtered PBF must not be regenerated")
            self.assertEqual(5, stats["processed"])
            self.assertEqual(5, stats["stored"])
            with index._db() as db:
                self.assertEqual(5, db.execute("SELECT COUNT(*) FROM address").fetchone()[0])

    def test_failed_publication_retries_without_replaying_completed_export(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            source.write_bytes(b"extract")
            completed = Mock()
            completed.stdout = io.StringIO("\n".join(self._feature(number) for number in range(4)) + "\n")
            completed.wait.return_value = 0
            completed.poll.return_value = 0
            completed.args = ["osmium", "export"]
            real_promote = index._promote_staging_index
            attempts = 0

            def flaky_promote(expected):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise RuntimeError("publication interrupted")
                return real_promote(expected)

            with patch("app.osm_address.shutil.which", return_value="/usr/bin/osmium"), patch("app.osm_address.subprocess.run") as run, patch("app.osm_address.subprocess.Popen", return_value=completed) as popen, patch.object(index, "_promote_staging_index", side_effect=flaky_promote):
                run.side_effect = lambda command, **_: Path(command[command.index("-o") + 1]).write_bytes(b"filtered")
                with self.assertRaisesRegex(RuntimeError, "publication interrupted"):
                    index.build(source)
                self.assertTrue(index._build_status()["export_complete"])
                stats = index.build(source)

            self.assertEqual(1, popen.call_count, "completed osmium stream must not be replayed")
            self.assertEqual(2, attempts)
            self.assertEqual(4, stats["stored"])

    def test_osmium_attributes_preserve_real_object_identity(self):
        feature = json.loads(self._feature(27))
        feature["properties"].update({"@type": "node", "@id": 99127})
        row = LocalAddressIndex._feature_row(feature)
        self.assertIsNotNone(row)
        self.assertEqual("node", row[8])
        self.assertEqual("99127", row[9])

    def test_missing_osm_id_is_stable_and_exact_duplicate_is_counted(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root)); line = self._feature(27)
            with index._db() as db:
                first = index._import_geojson_lines(db, [line])
                stored_id = db.execute("SELECT osm_id FROM address").fetchone()[0]
                second = index._import_geojson_lines(db, [line])
            self.assertEqual(1, first["inserted"])
            self.assertEqual(1, second["duplicates"])
            self.assertEqual(1, second["stored"])
            self.assertTrue(stored_id.startswith("sha256:"))

    def test_same_address_with_distinct_osm_objects_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            lines = [self._feature(27, feature_id="node/1"), self._feature(27, feature_id="way/1")]
            with index._db() as db:
                stats = index._import_geojson_lines(db, lines)
            self.assertEqual(2, stats["inserted"])
            self.assertEqual(2, stats["stored"])
            self.assertEqual(0, stats["duplicates"])

    def test_synthetic_identity_uses_coordinates_to_avoid_collisions(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            lines = [self._feature(27, lat="51.10"), self._feature(27, lat="51.11")]
            with index._db() as db:
                stats = index._import_geojson_lines(db, lines)
                ids = {row[0] for row in db.execute("SELECT osm_id FROM address")}
            self.assertEqual(2, stats["stored"])
            self.assertEqual(2, len(ids))

    def test_existing_osm_object_is_updated_without_replace(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            with index._db() as db:
                index._import_geojson_lines(db, [self._feature(27, feature_id="node/42", street="Altstraße")])
                stats = index._import_geojson_lines(db, [self._feature(27, feature_id="node/42", street="Neustraße")])
                street = db.execute("SELECT street FROM address WHERE osm_type='node' AND osm_id='42'").fetchone()[0]
            self.assertEqual(1, stats["updated"])
            self.assertEqual(1, stats["stored"])
            self.assertEqual("Neustraße", street)

    def test_synthetic_id_collision_is_rejected_instead_of_overwriting(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(Path(root))
            first = index._feature_row(json.loads(self._feature(27, street="Erste Straße")))
            second = index._feature_row(json.loads(self._feature(28, street="Zweite Straße")))
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            collision = (*second[:9], first[9], second[10])
            stats = {
                "processed": 2, "inserted": 0, "updated": 0,
                "duplicates": 0, "id_collisions": 0, "rejected": 0, "stored": 0,
            }
            with index._db() as db:
                index._store_batch(db, [first, collision], stats)
                stored = db.execute("SELECT street FROM address").fetchall()
            self.assertEqual(1, stats["inserted"])
            self.assertEqual(1, stats["id_collisions"])
            self.assertEqual(1, stats["rejected"])
            self.assertEqual([("Erste Straße",)], [tuple(row) for row in stored])


if __name__ == "__main__":
    unittest.main()
