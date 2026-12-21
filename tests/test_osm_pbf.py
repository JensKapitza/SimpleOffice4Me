import errno
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from app.osm_pbf import (
    PbfFormatError,
    PurePythonAddressIndex,
    decode_primitive_block,
    iter_file_blocks,
)


def _varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("varint helper expects unsigned input")
    result = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            result.append(byte | 0x80)
        else:
            result.append(byte)
            return bytes(result)


def _zigzag(value: int) -> int:
    return (value << 1) ^ (value >> 63)


def _field_varint(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


def _field_bytes(number: int, value: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _packed(values) -> bytes:
    return b"".join(_varint(int(value)) for value in values)


def _blob(block_type: str, payload: bytes) -> bytes:
    compressed = zlib.compress(payload)
    blob = _field_varint(2, len(payload)) + _field_bytes(3, compressed)
    header = _field_bytes(1, block_type.encode("ascii")) + _field_varint(3, len(blob))
    return len(header).to_bytes(4, "big") + header + blob


def _header_block() -> bytes:
    return _field_bytes(4, b"OsmSchema-V0.6") + _field_bytes(4, b"DenseNodes")


def _primitive_block(nodes) -> bytes:
    """Build one small, standards-shaped PrimitiveBlock with DenseNodes."""
    strings = [b""]
    for key in (
        b"addr:street",
        b"addr:housenumber",
        b"addr:postcode",
        b"addr:city",
        b"addr:country",
    ):
        if key not in strings:
            strings.append(key)
    for node in nodes:
        for value in (
            node["street"].encode(),
            node["house"].encode(),
            node["postal"].encode(),
            node["city"].encode(),
            b"DE",
        ):
            if value not in strings:
                strings.append(value)
    indexes = {value: index for index, value in enumerate(strings)}
    string_table = b"".join(_field_bytes(1, value) for value in strings)

    previous_id = previous_lat = previous_lon = 0
    id_deltas = []
    lat_deltas = []
    lon_deltas = []
    keys_vals = []
    for node in nodes:
        node_id = int(node["id"])
        lat = int(round(float(node["lat"]) * 1_000_000_000 / 100))
        lon = int(round(float(node["lon"]) * 1_000_000_000 / 100))
        id_deltas.append(_zigzag(node_id - previous_id))
        lat_deltas.append(_zigzag(lat - previous_lat))
        lon_deltas.append(_zigzag(lon - previous_lon))
        previous_id, previous_lat, previous_lon = node_id, lat, lon
        for key, value in (
            (b"addr:street", node["street"].encode()),
            (b"addr:housenumber", node["house"].encode()),
            (b"addr:postcode", node["postal"].encode()),
            (b"addr:city", node["city"].encode()),
            (b"addr:country", b"DE"),
        ):
            keys_vals.extend((indexes[key], indexes[value]))
        keys_vals.append(0)

    dense = (
        _field_bytes(1, _packed(id_deltas))
        + _field_bytes(8, _packed(lat_deltas))
        + _field_bytes(9, _packed(lon_deltas))
        + _field_bytes(10, _packed(keys_vals))
    )
    group = _field_bytes(2, dense)
    return _field_bytes(1, string_table) + _field_bytes(2, group)


def _write_pbf(path: Path, groups) -> None:
    content = bytearray(_blob("OSMHeader", _header_block()))
    for nodes in groups:
        content.extend(_blob("OSMData", _primitive_block(nodes)))
    path.write_bytes(bytes(content))


class PurePythonPbfTests(unittest.TestCase):
    def _node(self, number, *, city="Duisburg"):
        return {
            "id": number,
            "street": "Teststraße",
            "house": str(number),
            "postal": "47137",
            "city": city,
            "lat": "51.5001",
            "lon": "6.7502",
        }

    def test_iter_file_blocks_and_dense_nodes(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "test.osm.pbf"
            _write_pbf(source, [[self._node(101), self._node(102)]])
            blocks = list(iter_file_blocks(source))
            self.assertEqual(["OSMHeader", "OSMData"], [block.block_type for block in blocks])
            objects, scanned = decode_primitive_block(blocks[1].data)
            self.assertEqual(2, scanned)
            self.assertEqual([101, 102], [item.osm_id for item in objects])
            self.assertEqual("Teststraße", objects[0].tags["addr:street"])
            self.assertEqual("Duisburg", objects[0].tags["addr:city"])
            self.assertEqual("51.5001", objects[0].lat)
            self.assertEqual("6.7502", objects[0].lon)

    def test_build_indexes_pbf_without_osmium(self):
        with tempfile.TemporaryDirectory() as root:
            index = PurePythonAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            _write_pbf(source, [[self._node(101), self._node(102)]])
            stats = index.build(source)
            self.assertEqual(2, stats["scanned"])
            self.assertEqual(2, stats["processed"])
            self.assertEqual(2, stats["inserted"])
            self.assertEqual(2, stats["stored"])
            result = index.search("Teststr. 101 47137 Duisburg")
            self.assertEqual(1, len(result))
            self.assertEqual("node", result[0]["osm_type"])
            self.assertEqual("101", result[0]["osm_id"])
            self.assertEqual("Teststraße 101", result[0]["street"])
            self.assertEqual("python-pbf", index.status()["parser"])

    def test_city_build_filters_pbf_and_preserves_other_live_city(self):
        with tempfile.TemporaryDirectory() as root:
            index = PurePythonAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            _write_pbf(source, [[self._node(101), self._node(201, city="Berlin")]])
            index.build(source)
            _write_pbf(source, [[self._node(102), self._node(202, city="Berlin")]])
            stats = index.build(source, city="Duisburg")
            self.assertEqual(1, stats["processed"])
            with index._db() as db:
                rows = [tuple(row) for row in db.execute(
                    "SELECT city,osm_id FROM address ORDER BY city,osm_id"
                )]
            self.assertEqual([("Berlin", "201"), ("Duisburg", "102")], rows)

    def test_interrupted_build_resumes_from_confirmed_file_block(self):
        with tempfile.TemporaryDirectory() as root:
            index = PurePythonAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            _write_pbf(source, [[self._node(101)], [self._node(102)], [self._node(103)]])
            interrupted_at = 0

            def interrupt(progress):
                nonlocal interrupted_at
                if progress["processed"] >= 1:
                    interrupted_at = progress["bytes_processed"]
                    raise RuntimeError("intentional interruption")

            # The public progress callback is deliberately throttled to once
            # every two seconds. Advance its monotonic clock so this test
            # interrupts immediately after the first committed OSMData block
            # instead of accidentally waiting until the tiny fixture is done.
            with patch("app.osm_pbf.time.monotonic", side_effect=[100.0, 100.0, 103.0]):
                with self.assertRaisesRegex(RuntimeError, "intentional interruption"):
                    index.build(source, progress=interrupt)
            self.assertGreater(interrupted_at, 0)
            with index._open_db(index.staging_db_path, staging=True) as db:
                self.assertEqual(1, db.execute("SELECT COUNT(*) FROM address").fetchone()[0])

            stats = index.build(source)
            self.assertEqual(3, stats["processed"])
            self.assertEqual(3, stats["stored"])
            status = index.status()
            self.assertTrue(status["resumed"])
            self.assertGreater(status["resume_bytes"], 0)

    def test_partial_checkpoint_with_missing_or_extra_rows_restarts_from_source(self):
        for case in ("missing", "extra"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                index = PurePythonAddressIndex(Path(root))
                index.data_dir.mkdir(parents=True)
                source = index.data_dir / "test-latest.osm.pbf"
                _write_pbf(source, [[self._node(101)]])
                index.build(source)
                _write_pbf(source, [[self._node(102)], [self._node(103)], [self._node(104)]])
                data = source.read_bytes()

                def interrupt(progress):
                    if progress["processed"] >= 1:
                        raise RuntimeError("intentional interruption")

                with patch("app.osm_pbf.time.monotonic", side_effect=[100.0, 100.0, 103.0]):
                    with self.assertRaisesRegex(RuntimeError, "intentional interruption"):
                        index.build(source, progress=interrupt)
                with index._open_db(index.staging_db_path, staging=True) as db:
                    self.assertEqual(1, db.execute("SELECT COUNT(*) FROM address").fetchone()[0])
                    if case == "missing":
                        db.execute("DELETE FROM address")
                    else:
                        db.execute("UPDATE address SET osm_id = '999'")
                        row = list(db.execute("SELECT street,house_number,postal,city,country,state,"
                                              "lat,lon,osm_type,osm_id,normalized FROM address").fetchone())
                        row[9] = "102"
                        db.execute("INSERT INTO address(street,house_number,postal,city,country,state,"
                                   "lat,lon,osm_type,osm_id,normalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)", row)
                    db.commit()
                self.assertEqual(["101"], [row["osm_id"] for row in
                                           index.search("Teststr. 101 47137 Duisburg")])
                self.assertEqual(3, index.build(source)["stored"])
                self.assertFalse(index.status()["resumed"])
                with index._db() as db:
                    self.assertEqual(["102", "103", "104"], [row[0] for row in
                                     db.execute("SELECT osm_id FROM address ORDER BY osm_id")])
                self.assertEqual(data, source.read_bytes())

    def test_missing_staging_after_completed_status_failure_can_resume_next_build(self):
        with tempfile.TemporaryDirectory() as root:
            index = PurePythonAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            _write_pbf(source, [[self._node(101)], [self._node(102)], [self._node(103)]])
            data = source.read_bytes()
            write_status = index._write_build_status

            def fail_completion(**fields):
                if fields.get("completed_at"):
                    raise OSError(errno.ENOSPC, "status volume")
                return write_status(**fields)

            with patch.object(index, "_write_build_status", side_effect=fail_completion), self.assertLogs(
                "app.osm_pbf", "WARNING"
            ):
                self.assertEqual(3, index.build(source)["stored"])
            self.assertTrue(index._build_status()["parse_complete"])
            self.assertFalse(index._build_status()["completed_at"])
            self.assertFalse(index.staging_db_path.exists())

            import_pbf = index._import_pbf_resumable

            def interrupt_import(db, path, fingerprint, *, city="", progress=None):
                def interrupt(stats, offset):
                    if stats["processed"] >= 1:
                        raise RuntimeError("intentional second interruption")

                return import_pbf(db, path, fingerprint, city=city, progress=interrupt)

            with patch.object(index, "_import_pbf_resumable", side_effect=interrupt_import):
                with self.assertRaisesRegex(RuntimeError, "intentional second interruption"):
                    index.build(source)
            self.assertFalse(index._build_status()["parse_complete"])
            with index._open_db(index.staging_db_path, staging=True) as db:
                self.assertEqual(1, db.execute("SELECT COUNT(*) FROM address").fetchone()[0])
            self.assertEqual(["103"], [row["osm_id"] for row in index.search("Teststr. 103 47137 Duisburg")])

            self.assertEqual(3, index.build(source)["stored"])
            self.assertTrue(index.status()["resumed"])
            self.assertGreater(index.status()["resume_bytes"], 0)
            self.assertEqual(["103"], [row["osm_id"] for row in index.search("Teststr. 103 47137 Duisburg")])
            self.assertEqual(data, source.read_bytes())

    def test_completed_staging_count_must_match_before_resumed_publication(self):
        for case in ("valid", "missing_row", "missing_count", "invalid_count"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                index = PurePythonAddressIndex(Path(root))
                index.data_dir.mkdir(parents=True)
                source = index.data_dir / "test-latest.osm.pbf"
                _write_pbf(source, [[self._node(101)]])
                index.build(source)
                _write_pbf(source, [[self._node(102), self._node(103)]])
                data = source.read_bytes()

                # The parse completed but the live transaction could not start.
                with patch.object(index, "_promote_staging_index", side_effect=OSError(errno.ENOSPC, "disk")):
                    with self.assertRaises(OSError):
                        index.build(source)
                checkpoint = index._build_status()
                self.assertTrue(checkpoint["parse_complete"])
                self.assertEqual(2, checkpoint["imported_stored"])

                if case == "missing_row":
                    with index._open_db(index.staging_db_path, staging=True) as db:
                        db.execute("DELETE FROM address WHERE osm_id = ?", ("103",))
                elif case == "missing_count":
                    index._write_build_status(imported_stored=None)
                elif case == "invalid_count":
                    index._write_build_status(imported_stored="2")

                if case == "valid":
                    self.assertEqual(2, index.build(source)["stored"])
                    self.assertTrue(index.status()["resumed"])
                    self.assertEqual(["102"], [row["osm_id"] for row in index.search("Teststr. 102 47137 Duisburg")])
                else:
                    with patch.object(index, "_promote_staging_index", wraps=index._promote_staging_index) as promote:
                        with self.assertRaisesRegex(RuntimeError, "staging checkpoint is incomplete"):
                            index.build(source)
                        promote.assert_not_called()
                    self.assertEqual(["101"], [row["osm_id"] for row in index.search("Teststr. 101 47137 Duisburg")])
                    self.assertEqual([], index.search("Teststr. 102 47137 Duisburg"))
                    with index._open_db(index.staging_db_path, staging=True) as db:
                        self.assertEqual(1 if case == "missing_row" else 2,
                                         db.execute("SELECT COUNT(*) FROM address").fetchone()[0])
                self.assertEqual(data, source.read_bytes())

    def test_invalid_completed_checkpoint_does_not_destroy_staging(self):
        for case in ("missing", "wrong_source", "array", "null", "broken", "legacy", "overflow"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                index = PurePythonAddressIndex(Path(root))
                index.data_dir.mkdir(parents=True)
                source = index.data_dir / "test-latest.osm.pbf"
                _write_pbf(source, [[self._node(101)]])
                index.build(source)
                _write_pbf(source, [[self._node(102), self._node(103)]])
                data = source.read_bytes()
                with patch.object(index, "_promote_staging_index", side_effect=OSError(errno.ENOSPC, "disk")):
                    with self.assertRaises(OSError):
                        index.build(source)
                self.assertTrue(index._build_status()["parse_complete"])
                with index._open_db(index.staging_db_path, staging=True) as db:
                    if case == "missing":
                        db.execute("DELETE FROM build_progress")
                    elif case == "wrong_source":
                        db.execute("UPDATE build_progress SET source_fingerprint = ?", ("other",))
                    else:
                        payload = {
                            "array": "[]",
                            "null": "null",
                            "broken": "{",
                            "legacy": '{"_parser_version":"old"}',
                            "overflow": '{"_parser_version":"python-pbf-v1","_pbf_offset":1e999}',
                        }[case]
                        db.execute("UPDATE build_progress SET stats_json = ?", (payload,))
                    db.commit()
                    before = [tuple(row) for row in db.execute("SELECT * FROM build_progress")]
                with patch.object(index, "_promote_staging_index", wraps=index._promote_staging_index) as promote:
                    with self.assertRaisesRegex(RuntimeError, "staging checkpoint is incomplete"):
                        index.build(source)
                    promote.assert_not_called()
                with index._open_db(index.staging_db_path, staging=True) as db:
                    self.assertEqual(before, [tuple(row) for row in db.execute("SELECT * FROM build_progress")])
                    self.assertEqual(
                        ["102", "103"], [row[0] for row in db.execute("SELECT osm_id FROM address ORDER BY osm_id")]
                    )
                self.assertEqual(["101"], [row["osm_id"] for row in index.search("Teststr. 101 47137 Duisburg")])
                self.assertEqual([], index.search("Teststr. 102 47137 Duisburg"))
                self.assertEqual(data, source.read_bytes())

    def test_promotion_failure_keeps_previous_addresses_and_source(self):
        with tempfile.TemporaryDirectory() as root:
            index = PurePythonAddressIndex(Path(root))
            index.data_dir.mkdir(parents=True)
            source = index.data_dir / "test-latest.osm.pbf"
            _write_pbf(source, [[self._node(101)]])
            index.build(source)
            _write_pbf(source, [[self._node(102), self._node(103)]])
            data = source.read_bytes()
            promote = index._promote_staging_index

            def write_transaction(count):
                with patch.object(index, "_create_search_indexes", side_effect=OSError(errno.ENOSPC, "disk")):
                    return promote(count)

            with patch.object(index, "_promote_staging_index", side_effect=write_transaction):
                with self.assertRaises(OSError) as exc:
                    index.build(source)
            self.assertEqual(errno.ENOSPC, exc.exception.errno)
            self.assertEqual(["101"], [row["osm_id"] for row in index.search("Teststr. 101 47137 Duisburg")])
            self.assertEqual([], index.search("Teststr. 102 47137 Duisburg"))
            self.assertTrue(index.staging_db_path.exists())
            self.assertEqual(data, source.read_bytes())

    def test_full_status_volume_after_promotion_warns_but_latest_addresses_are_searchable(self):
        cases = (
            ("_write_build_status", "completed_at", errno.ENOSPC),
            ("_write_build_status", "completed_at", getattr(errno, "EDQUOT", errno.ENOSPC)),
            ("_write_status", "indexed_at", errno.ENOSPC),
        )
        for method, marker, error in cases:
            with self.subTest(method=method, error=error), tempfile.TemporaryDirectory() as root:
                index = PurePythonAddressIndex(Path(root))
                index.data_dir.mkdir(parents=True)
                source = index.data_dir / "test-latest.osm.pbf"
                _write_pbf(source, [[self._node(101)]])
                index.build(source)
                _write_pbf(source, [[self._node(102), self._node(103)]])
                data = source.read_bytes()
                actual = getattr(index, method)

                def fail_completed(**fields):
                    if fields.get(marker):
                        raise OSError(error, "status volume")
                    return actual(**fields)

                with patch.object(index, method, side_effect=fail_completed), self.assertLogs("app.osm_pbf", "WARNING") as logs:
                    stats = index.build(source)
                self.assertIn("Kein neuer Download nötig", " ".join(logs.output))
                self.assertEqual(2, stats["stored"])
                if method == "_write_build_status":
                    status = index.status()
                    self.assertEqual("ready", status["state"])
                    self.assertTrue(status["ready"])
                    self.assertEqual(2, status["count"])
                self.assertEqual([], index.search("Teststr. 101 47137 Duisburg"))
                self.assertEqual(["102"], [row["osm_id"] for row in index.search("Teststr. 102 47137 Duisburg")])
                self.assertEqual(["103"], [row["osm_id"] for row in index.search("Teststr. 103 47137 Duisburg")])
                self.assertEqual(data, source.read_bytes())

    def test_full_volume_during_postcommit_cleanup_keeps_published_index(self):
        for error in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            for suffix in ("", "-journal", "-wal", "-shm"):
                with self.subTest(error=error, suffix=suffix), tempfile.TemporaryDirectory() as root:
                    index = PurePythonAddressIndex(Path(root))
                    index.data_dir.mkdir(parents=True)
                    source = index.data_dir / "test-latest.osm.pbf"
                    _write_pbf(source, [[self._node(101)]])
                    index.build(source)
                    _write_pbf(source, [[self._node(102), self._node(103)]])
                    data = source.read_bytes()
                    target = Path(str(index.staging_db_path) + suffix)
                    promote = index._promote_staging_index
                    unlink = Path.unlink
                    published = False

                    def promote_then_mark(count):
                        nonlocal published
                        result = promote(count)
                        published = True
                        return result

                    def fail_cleanup(path, *args, **kwargs):
                        if published and path == target:
                            raise OSError(error, "synthetic cleanup failure")
                        return unlink(path, *args, **kwargs)

                    with patch.object(index, "_promote_staging_index", side_effect=promote_then_mark), \
                            patch.object(Path, "unlink", new=fail_cleanup), \
                            self.assertLogs("app.osm_pbf", "WARNING") as logs:
                        self.assertEqual(2, index.build(source)["stored"])
                    self.assertIn("Staging-Bereinigung fehlgeschlagen", " ".join(logs.output))
                    self.assertTrue(index._build_status()["completed_at"])
                    self.assertEqual("ready", index.status()["state"])
                    self.assertEqual([], index.search("Teststr. 101 47137 Duisburg"))
                    self.assertEqual(["102"], [row["osm_id"] for row in
                                               index.search("Teststr. 102 47137 Duisburg")])
                    self.assertEqual(data, source.read_bytes())
                    self.assertEqual(2, index.build(source)["stored"])
                    self.assertFalse(index.staging_db_path.exists())

    def test_corrupt_zlib_blob_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "bad.osm.pbf"
            payload = _field_varint(2, 100) + _field_bytes(3, b"not-zlib")
            header = _field_bytes(1, b"OSMHeader") + _field_varint(3, len(payload))
            source.write_bytes(len(header).to_bytes(4, "big") + header + payload)
            with self.assertRaisesRegex(PbfFormatError, "zlib"):
                list(iter_file_blocks(source))


if __name__ == "__main__":
    unittest.main()
