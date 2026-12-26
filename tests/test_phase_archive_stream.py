"""Exact large RAW bounds, canonical SPG2 framing, and private staged handoff."""
import hashlib
import os
import struct
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryFile
import unittest

from app import phase_archive, phase_archive_stream as stream
from tools import phasegrid_codec


BLOCK = hashlib.shake_256(b"synthetic raw archive test block").digest(64 * 1024)


class BoundedFile:
    """Pass through a real regular file, reject any unbounded read or write."""
    def __init__(self, file):
        self.file = file
        self.max_read = 0
        self.max_write = 0
        self.read_count = 0

    def read(self, size=-1):
        assert 0 <= size <= stream.CHUNK_BYTES
        self.max_read = max(self.max_read, size)
        self.read_count += 1
        return self.file.read(size)

    def write(self, data):
        assert len(data) <= stream.CHUNK_BYTES
        self.max_write = max(self.max_write, len(data))
        return self.file.write(data)

    def __getattr__(self, name):
        return getattr(self.file, name)


def fixture(file, size):
    digest = hashlib.sha256()
    left = size
    while left:
        chunk = BLOCK[:min(left, len(BLOCK))]
        file.write(chunk)
        digest.update(chunk)
        left -= len(chunk)
    file.flush()
    file.seek(0)
    return digest.hexdigest()


def outer_hash(file):
    file.seek(36)
    digest = hashlib.sha256()
    while chunk := file.read(stream.CHUNK_BYTES):
        digest.update(chunk)
    return digest.digest()


def equal_files(test, first, second):
    first.seek(0)
    second.seek(0)
    while True:
        chunk = first.read(stream.CHUNK_BYTES)
        test.assertEqual(chunk, second.read(stream.CHUNK_BYTES))
        if not chunk:
            break


class LargeRawArchiveTests(unittest.TestCase):
    def test_exact_reported_large_file_and_150_mib_roundtrip_without_whole_file_buffers(self):
        for size in (64_178_446, 157_286_400):
            with self.subTest(size=size), TemporaryFile() as original, TemporaryFile() as packed, TemporaryFile() as restored:
                source, archive, output = map(BoundedFile, (original, packed, restored))
                digest = fixture(source, size)
                info = stream.encode_large_raw(source, archive, size=size, sha256=digest, filename="synthetic.bin")
                self.assertEqual((size, digest, "raw", "synthetic.bin"),
                                 (info.original_size, info.original_sha256, info.mode, info.filename))
                name = b"synthetic.bin"
                prefix = bytes((phase_archive.GRID, len(name))) + name + phasegrid_codec.HEADER.pack(
                    phasegrid_codec.MAGIC, size, bytes.fromhex(digest), 0)[4:] + bytes((phasegrid_codec.RAW,))
                self.assertEqual(size + 36 + len(prefix), info.archive_size)
                self.assertEqual(info.archive_size, os.fstat(archive.fileno()).st_size)
                archive.seek(0)
                self.assertEqual(phase_archive.MAGIC, archive.read(4))
                self.assertEqual(outer_hash(archive), (archive.seek(4), archive.read(32))[1])
                self.assertEqual(prefix, archive.read(len(prefix)))
                self.assertEqual(info, stream.inspect_large_raw(archive))
                decoded = stream.decode_large_raw(archive, output)
                self.assertEqual(info, decoded)
                equal_files(self, source, output)
                self.assertEqual(stream.CHUNK_BYTES, source.max_read)
                self.assertLessEqual(archive.max_read, stream.CHUNK_BYTES)
                self.assertLessEqual(archive.max_write, stream.CHUNK_BYTES)
                self.assertLessEqual(output.max_write, stream.CHUNK_BYTES)
                if size == 64_178_446:
                    # An independently staged second artifact from the same
                    # revision has exactly the measured hash and bytes.
                    with TemporaryFile() as second:
                        other = stream.encode_large_raw(source, BoundedFile(second), size=size,
                                                        sha256=digest, filename="synthetic.bin")
                        self.assertEqual(info, other)
                        equal_files(self, archive, BoundedFile(second))

    def test_size_cap_is_checked_before_read_and_small_mode_is_not_widened(self):
        for size in (phase_archive.SINGLE_LIMIT, 157_286_401):
            with self.subTest(size=size), TemporaryFile() as original, TemporaryFile() as output:
                original.truncate(size)  # sparse synthetic file, no payload allocation
                source = BoundedFile(original)
                with self.assertRaises(ValueError):
                    stream.encode_large_raw(source, output, size=size, sha256="0" * 64, filename="f.bin")
                self.assertEqual(0, source.read_count)
                self.assertEqual(0, os.fstat(output.fileno()).st_size)
        self.assertEqual(16 * 1024 * 1024, phase_archive.SINGLE_LIMIT)
        self.assertEqual(4 * 1024 * 1024, phase_archive.LIMIT)
        self.assertEqual(16 * 1024 * 1024, phasegrid_codec.LIMIT)

    def test_rejects_corruption_extra_bytes_and_non_raw_or_noncanonical_frames(self):
        size = phase_archive.SINGLE_LIMIT + 1
        with TemporaryFile() as original, TemporaryFile() as archive, TemporaryFile() as output:
            digest = fixture(original, size)
            info = stream.encode_large_raw(original, archive, size=size, sha256=digest, filename="safe.bin")
            header_size = info.archive_size - size
            # Structural violations are rejected even with a recomputed outer digest.
            for offset, replacement in (
                (0, b"SPG1"), (36, bytes((phase_archive.PHASEPACK,))),
                (36, bytes((phase_archive.GROUP,))), (37, b"\x00"),
                (38, b"/"), (38, b"\xff"),
                (38 + len("safe.bin"), struct.pack(">I", 157_286_401)),
                (header_size - 2, b"\x01"),  # nonzero table count
                (header_size - 1, bytes((phasegrid_codec.PALETTE,))),
            ):
                with self.subTest(offset=offset, replacement=replacement):
                    archive.seek(offset)
                    original_header = archive.read(len(replacement))
                    archive.seek(offset)
                    archive.write(replacement)
                    archive.flush()
                    archive.seek(4)
                    previous_outer = archive.read(32)
                    updated_outer = outer_hash(archive)
                    archive.seek(4)
                    archive.write(updated_outer)
                    archive.flush()
                    with self.assertRaises(ValueError):
                        stream.decode_large_raw(archive, output)
                    self.assertEqual(0, os.fstat(output.fileno()).st_size)
                    archive.seek(offset)
                    archive.write(original_header)
                    archive.seek(4)
                    archive.write(previous_outer)
                    archive.flush()
            # Body corruption with a freshly valid outer hash must still fail
            # the original SHA-256, leaving no extracted partial artifact.
            archive.seek(header_size)
            old = archive.read(1)
            archive.seek(header_size)
            archive.write(bytes((old[0] ^ 1,)))
            archive.flush()
            archive.seek(4)
            previous_outer = archive.read(32)
            updated_outer = outer_hash(archive)
            archive.seek(4)
            archive.write(updated_outer)
            archive.flush()
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                stream.decode_large_raw(archive, output)
            self.assertEqual(0, os.fstat(output.fileno()).st_size)
            archive.seek(header_size)
            archive.write(old)
            archive.seek(4)
            archive.write(previous_outer)
            archive.flush()
            self.assertEqual(info, stream.inspect_large_raw(archive))
            archive.seek(4)
            digest_byte = archive.read(1)
            archive.seek(4)
            archive.write(bytes((digest_byte[0] ^ 1,)))
            archive.flush()
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                stream.inspect_large_raw(archive)
            archive.seek(4)
            archive.write(digest_byte)
            archive.flush()
            archive.seek(0, os.SEEK_END)
            archive.write(b"x")
            archive.flush()
            with self.assertRaisesRegex(ValueError, "length mismatch"):
                stream.decode_large_raw(archive, output)
            archive.truncate(info.archive_size - 1)
            archive.flush()
            with self.assertRaisesRegex(ValueError, "length mismatch"):
                stream.decode_large_raw(archive, output)
            self.assertEqual(0, os.fstat(output.fileno()).st_size)

    def test_staged_digest_mismatch_clears_output_and_existing_files_are_untouched(self):
        size = phase_archive.SINGLE_LIMIT + 1
        with TemporaryFile() as original, TemporaryFile() as output:
            digest = fixture(original, size)
            with self.assertRaises(ValueError):
                stream.encode_large_raw(original, output, size=size, sha256="a" * 64, filename="f.bin")
            self.assertEqual(0, os.fstat(output.fileno()).st_size)
            with self.assertRaises(ValueError):
                stream.encode_large_raw(original, original, size=size, sha256=digest, filename="f.bin")
            output.write(b"existing")
            output.flush()
            with self.assertRaises(ValueError):
                stream.encode_large_raw(original, output, size=size, sha256=digest, filename="f.bin")
            output.seek(0)
            self.assertEqual(b"existing", output.read(8))
            self.assertEqual(size, os.fstat(original.fileno()).st_size)

    def test_independent_handoff_slot_until_actual_close_including_partial_read_and_error(self):
        size = phase_archive.SINGLE_LIMIT + 1
        with TemporaryFile() as original:
            digest = fixture(original, size)
            args = {"size": size, "sha256": digest, "filename": "../CON.txt"}
            lease = stream.prepare_large_raw(original, **args)
            try:
                self.assertNotIn("/", lease.info.filename)
                self.assertEqual(phase_archive.MAGIC, lease.read(4))
                self.assertEqual(stream.CHUNK_BYTES, len(lease.read(2 * stream.CHUNK_BYTES)))
                with self.assertRaises(ValueError):
                    lease.read(-1)
                with self.assertRaises(stream.LargeRawBusy):
                    stream.prepare_large_raw(original, **args)
            finally:
                with ThreadPoolExecutor(max_workers=2) as workers:
                    list(workers.map(lambda _: lease.close(), range(2)))
            self.assertTrue(lease.closed)
            with self.assertRaises(ValueError):
                stream.prepare_large_raw(original, **{**args, "sha256": "0" * 64})
            with stream.prepare_large_raw(original, **args) as again:
                self.assertEqual(lease.info, again.info)
                self.assertEqual(phase_archive.MAGIC, again.read(4))


    def test_verified_storage_revalidation_and_slot_cover_provisional_stage(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.document_store import DocumentStore
        from app.virtual_filesystem import VirtualFileSystem
        from app.v2.contracts import LogicalObjectId
        from app.v2.storage_runtime import storage_for

        size = phase_archive.SINGLE_LIMIT + 1
        with TemporaryDirectory() as directory, TemporaryFile() as original:
            root = Path(directory)
            digest = fixture(original, size)
            store = DocumentStore(root)
            document = store.import_upload(BoundedFile(original), "synthetic.bin", "scanner", max_bytes=size)
            self.assertEqual(digest, document["sha256"])
            object_id = LogicalObjectId(document["document_id"])
            storage = storage_for(root, "scanner")
            stored = storage.stat(object_id).value
            self.assertIsNotNone(stored)
            self.assertEqual(size, stored.size)
            grants = VirtualFileSystem(root, administrators={"owner"})
            grants.set_grants(".", {"owner": "manage", "scanner": "read"}, "owner")
            callback_calls = []

            def revalidate():
                callback_calls.append("check")
                current = store.get_document(document["document_id"])
                if not grants.allows("scanner", current["last_path"], "read"):
                    raise PermissionError("fixture access revoked")
                # The slot is still held at the post-pack access check.
                with self.assertRaises(stream.LargeRawBusy):
                    stream.prepare_large_raw(original, size=size, sha256=digest, filename="synthetic.bin")
                result = storage.stat(object_id)
                self.assertTrue(result.ok)
                return result.value, current["sha256"]

            args = {"sha256": digest, "filename": "synthetic.bin", "revalidate": revalidate}
            with stream.prepare_verified_large_raw(storage, stored, **args) as lease:
                self.assertEqual(digest, lease.info.original_sha256)
                self.assertEqual([ "check" ], callback_calls)
                self.assertEqual(phase_archive.MAGIC, lease.read(4))
            # Revocation before handoff must not leak the verified staged bytes.
            def revoked():
                grants.set_grants(".", {"owner": "manage"}, "owner")
                return revalidate()
            with self.assertRaises(PermissionError):
                stream.prepare_verified_large_raw(storage, stored, **{**args, "revalidate": revoked})
            grants.set_grants(".", {"owner": "manage", "scanner": "read"}, "owner")
            def changed():
                value, _digest = revalidate()
                return value, "0" * 64
            with self.assertRaisesRegex(ValueError, "revision changed"):
                stream.prepare_verified_large_raw(storage, stored, **{**args, "revalidate": changed})
            # Slot released after the error; a fresh actual authorized stage still works.
            with stream.prepare_verified_large_raw(storage, stored, **args) as again:
                self.assertEqual(digest, again.info.original_sha256)
            self.assertEqual(digest, store.get_document(document["document_id"])["sha256"])
