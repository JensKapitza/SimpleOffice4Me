"""One private virtual app through the existing Screen viewer, using test accounts."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from functools import partial
from pathlib import Path
import socket
import sys
import tempfile
from threading import Thread
from unittest.mock import patch

from werkzeug.serving import make_server

from app import screen_share
from app.screen_headless_channel import connect_private_channel, serve_private_channel
from app.screen_headless_peer import open_private_video_peer
from app.screen_headless_source import LocalAppProfile, fixed_gedit_frames, private_x11_frames
from app.screen_headless_worker import run_headless_view
from simpleoffice_linux_worker_profiles import LINUX_REMOTE_PRESETS
from tests.browser.screen_support_smoke import fixture, TOKEN
from tools.screen_headless_gedit_smoke import wait_for_gedit_window


class SyntheticFrames:
    width = 320
    height = 240
    frames_per_second = 5

    def __init__(self, *, source_ends=False, color="red"):
        self.remaining = 15 if source_ends else None
        self.pixel = {"red": b"\xe6\x14\x28", "blue": b"\x28\x14\xe6"}[color]

    async def read(self):
        await asyncio.sleep(.2)
        if self.remaining is not None:
            if self.remaining == 0:
                raise EOFError("The synthetic source ended")
            self.remaining -= 1
        return self.pixel * (self.width * self.height)


@asynccontextmanager
async def synthetic_frames(*, source_ends, color="red"):
    yield SyntheticFrames(source_ends=source_ends, color=color)


@asynccontextmanager
async def private_application_peer(reported, *, chromium_only: bool, source_ends: bool, gedit: bool = False, fixture_color: str = 'red'):
    profile = LocalAppProfile(
        ("/usr/bin/xmessage", "-geometry", "300x180+10+10", "-bg", "red", "Disposable SimpleOffice window"),
        width=320, height=240, frames_per_second=5,
    )
    if gedit:
        source_factory = fixed_gedit_frames
    elif chromium_only:
        source_factory = partial(synthetic_frames, source_ends=source_ends, color=fixture_color)
    else:
        source_factory = partial(private_x11_frames, profile)
    stage = "private-display"
    try:
        async with source_factory() as source:
            if gedit:
                print("screen_headless_gedit_stage=private-display-ready", flush=True)
                stage = "first-visible-frame"
                await wait_for_gedit_window(source)
                print("screen_headless_gedit_stage=first-visible-frame-ready", flush=True)
            stage = "media-offer"
            async with open_private_video_peer(source, local_ip="127.0.0.1", viewer_ip="127.0.0.1") as peer:
                if gedit:
                    print("screen_headless_gedit_stage=media-offer-created", flush=True)
                stage = "session"
                yield peer
            reported.append(peer._peer.connectionState)
    except (AssertionError, EOFError, OSError, RuntimeError, ValueError):
        if gedit:
            print(f"screen_headless_gedit_stage={stage}-failed", flush=True)
        raise


@asynccontextmanager
async def separate_application_peer(reported, *, chromium_only: bool, worker_expires: bool, source_ends: bool, gedit: bool = False, fixture_color: str = 'red'):
    parent, child = socket.socketpair()
    with parent, child:
        command = [sys.executable, "-m", "tools.screen_headless_viewer_smoke", "--worker-fd", str(child.fileno())]
        if gedit:
            command.append("--gedit")
        if chromium_only:
            command.extend(["--chromium-only", "--fixture-color", fixture_color])
        if worker_expires:
            command.append("--worker-expires")
        if source_ends:
            command.append("--source-ends")
        process = await asyncio.create_subprocess_exec(*command, pass_fds=(child.fileno(),))
        child.close()
        try:
            async with connect_private_channel(parent) as peer:
                yield peer
            assert await asyncio.wait_for(process.wait(), 6) == 0
            reported.append("closed")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()


async def _run_child(worker_fd: int, *, chromium_only: bool, worker_expires: bool, source_ends: bool, gedit: bool = False, fixture_color: str = 'red'):
    reported = []
    with socket.socket(fileno=worker_fd) as endpoint, patch(
        "aioice.ice.get_host_addresses", return_value=["127.0.0.1"]
    ):
        endpoint.set_inheritable(False)
        opener = partial(private_application_peer, reported, chromium_only=chromium_only,
                         source_ends=source_ends, gedit=gedit, fixture_color=fixture_color)
        deadline = 20 if worker_expires else 40
        result = await serve_private_channel(endpoint, opener, lifetime_seconds=deadline)
        assert result == ("expired" if worker_expires else "closed"), result
        if not worker_expires:
            assert reported == ["closed"]


_HAS_RED = """() => {
    const v = document.querySelector('#screen-remote-video');
    if (!v || v.readyState < 2 || !v.videoWidth) return false;
    const canvas = document.createElement('canvas');
    canvas.width = v.videoWidth; canvas.height = v.videoHeight;
    const c = canvas.getContext('2d'); c.drawImage(v, 0, 0);
    const p = c.getImageData(0, 0, canvas.width, canvas.height).data;
    let red = 0;
    for (let i = 0; i < p.length; i += 28)
        if (p[i] > 170 && p[i+1] < 80 && p[i+2] < 80) red++;
    return red > 1000;
}"""


_HAS_BLUE = _HAS_RED.replace("p[i] > 170", "p[i] < 80").replace("p[i+2] < 80", "p[i+2] > 170")


_HAS_GEDIT = """([width, height]) => {
    const video = document.querySelector('#screen-remote-video');
    if (!video || video.readyState < 2 || video.videoWidth !== width || video.videoHeight !== height) return false;
    const canvas = document.createElement('canvas');
    canvas.width = width; canvas.height = height;
    const context = canvas.getContext('2d'); context.drawImage(video, 0, 0);
    const pixels = context.getImageData(0, 0, width, height).data;
    const lanes = Array(8).fill(0);
    for (let i = 0; i < pixels.length; i += 116) {
        const luminance = (pixels[i] * 54 + pixels[i + 1] * 183 + pixels[i + 2] * 19) >> 8;
        lanes[luminance >> 5]++;
    }
    // A flat frame (including a black placeholder) or a uniform red frame cannot pass.
    // Quantization tolerates codec changes to the exact GTK RGB values.
    return lanes.filter(count => count >= 12).length >= 3;
}"""


@asynccontextmanager
async def check_viewer(origin, view, executable, *, gedit=False, viewer="viewer", fixture_color="red"):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=executable, args=[
            "--allow-loopback-in-peer-connection", "--disable-features=WebRtcHideLocalIpsWithMdns",
        ])
        try:
            page = await browser.new_page(extra_http_headers={"X-Test-Actor": viewer})
            path = "/screen/view/" + view["join_code"]
            response = await page.goto(origin + path)
            assert response.status == 200
            if gedit:
                preset = LINUX_REMOTE_PRESETS["gedit"]
                await page.wait_for_function(_HAS_GEDIT, arg=[preset.width, preset.height], timeout=16_000)
            else:
                await page.wait_for_function(_HAS_RED if fixture_color == "red" else _HAS_BLUE, timeout=16_000)
            assert await page.locator("#screen-support-panel").count() == 0
            yield page
        finally:
            await browser.close()


async def wait_view(published, managed):
    ready = asyncio.create_task(published.get())
    try:
        done, _ = await asyncio.wait((ready, managed), timeout=12, return_when=asyncio.FIRST_COMPLETED)
        if managed in done:
            raise RuntimeError(f"Media worker ended before publication: {managed.result()}")
        if ready not in done:
            raise TimeoutError("Private media worker did not publish its offer")
        return ready.result()
    finally:
        if not ready.done():
            ready.cancel()
            with suppress(asyncio.CancelledError):
                await ready


async def smoke(executable, *, chromium_only: bool, worker_expires: bool, source_ends: bool, gedit: bool = False):
    # This fixture has no external interfaces, real accounts or access to a host desktop.
    with (tempfile.TemporaryDirectory() as state, patch.object(screen_share, "audit"),
          patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"])):
        app = fixture(state)
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        client = app.test_client()
        offered, closed = asyncio.Queue(), []
        opener = partial(separate_application_peer, closed, chromium_only=chromium_only,
                         worker_expires=worker_expires, source_ends=source_ends, gedit=gedit)
        managed = asyncio.create_task(run_headless_view(
            "owner", "viewer", opener, offered.put_nowait, lifetime_seconds=35))
        try:
            view = await wait_view(offered, managed)
            path = "/screen/view/" + view["join_code"]
            endpoint = "/screen/api/sessions/" + view["session_id"]
            for actor in ("owner", "uninvited"):
                assert client.get(path, headers={"X-Test-Actor": actor}).status_code == 404
            async with check_viewer(origin, view, executable, gedit=gedit) as page:
                assert client.delete(endpoint, headers={"X-Test-Actor": "viewer", "X-CSRF-Token": TOKEN}).status_code == 403
                if source_ends:
                    assert "worker-closed" == await asyncio.wait_for(managed, 8)
                elif worker_expires:
                    assert "worker-closed" == await asyncio.wait_for(managed, 23)
                else:
                    assert client.delete(endpoint, headers={"X-Test-Actor": "owner", "X-CSRF-Token": TOKEN}).status_code == 200
                    assert "closed" == await asyncio.wait_for(managed, 4)
                await page.wait_for_function("document.querySelector('#screen-remote-video').srcObject === null")
                assert not screen_share.headless_receiver_signals(view["session_id"], 0)
                assert client.get(path, headers={"X-Test-Actor": "viewer"}).status_code == 404
                assert closed == ["closed"]
        finally:
            managed.cancel()
            with suppress(asyncio.CancelledError):
                await managed
            server.shutdown()
            thread.join(timeout=3)
            screen_share._sessions.clear()
    kind = "gedit" if gedit else ("synthetic" if chromium_only else "xvfb")
    print(f"screen_headless_{kind}_to_browser=pass", flush=True)
    print("screen_headless_separate_worker=pass", flush=True)
    if worker_expires:
        print("screen_headless_worker_expiry_revokes_browser=pass", flush=True)
    if source_ends:
        print("screen_headless_source_eof_revokes_browser=pass", flush=True)


async def smoke_isolated_views(executable):
    """Two independent loopback workers and two synthetic viewers."""
    with (tempfile.TemporaryDirectory() as state, patch.object(screen_share, "audit"),
          patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"])):
        app = fixture(state)
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            client = app.test_client()
            offered = [asyncio.Queue(), asyncio.Queue()]
            closed = [[], []]
            colors = ("red", "blue")
            viewers = ("viewer-first", "viewer-second")
            workers = [
                asyncio.create_task(run_headless_view(
                    "owner", viewer, partial(separate_application_peer, finished, chromium_only=True,
                                             worker_expires=False, source_ends=False, fixture_color=color),
                    queue.put_nowait, lifetime_seconds=35,
                ))
                for viewer, finished, color, queue in zip(viewers, closed, colors, offered, strict=True)
            ]

            def route(view, viewer):
                return client.get("/screen/view/" + view["join_code"], headers={"X-Test-Actor": viewer})

            def close(view):
                return client.delete("/screen/api/sessions/" + view["session_id"],
                                     headers={"X-Test-Actor": "owner", "X-CSRF-Token": TOKEN})

            try:
                first, second = await asyncio.gather(*(wait_view(q, w) for q, w in zip(offered, workers, strict=True)))
                assert first["session_id"] != second["session_id"]
                assert route(first, viewers[1]).status_code == route(second, viewers[0]).status_code == 404
                async with AsyncExitStack() as stack:
                    page_a = await stack.enter_async_context(check_viewer(origin, first, executable, viewer=viewers[0]))
                    page_b = await stack.enter_async_context(check_viewer(
                        origin, second, executable, viewer=viewers[1], fixture_color="blue",
                    ))
                    assert not await page_a.evaluate(_HAS_BLUE)
                    assert not await page_b.evaluate(_HAS_RED)
                    async def stop_view(view, viewer, page, worker):
                        # DELETE is idempotent even for a missing session. Confirm
                        # the owner is closing a still-live viewer before calling it.
                        assert not worker.done()
                        assert route(view, viewer).status_code == 200
                        assert close(view).status_code == 200
                        # Chromium reacts to revoked signaling by closing its peer.
                        # Either side may observe that shutdown first.
                        reason = await asyncio.wait_for(worker, 5)
                        assert reason in {"closed", "worker-closed"}, reason
                        await page.wait_for_function(
                            "document.querySelector('#screen-remote-video').srcObject === null"
                        )
                        assert route(view, viewer).status_code == 404

                    await stop_view(first, viewers[0], page_a, workers[0])
                    assert closed == [["closed"], []]
                    assert not workers[1].done()
                    assert route(second, viewers[1]).status_code == 200
                    playback = "document.querySelector('#screen-remote-video').getVideoPlaybackQuality().totalVideoFrames"
                    previous_frame = await page_b.evaluate(playback)
                    await page_b.wait_for_function(f"() => ({playback}) > {previous_frame}", timeout=5_000)
                    assert await page_b.evaluate(_HAS_BLUE)
                    assert not await page_b.evaluate(_HAS_RED)
                    await stop_view(second, viewers[1], page_b, workers[1])
                    assert closed == [["closed"], ["closed"]]
            finally:
                for task in workers:
                    task.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                server.shutdown()
                thread.join(timeout=3)
                screen_share._sessions.clear()
    print("screen_headless_two_viewers_isolated=pass", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium-executable", type=lambda x: str(Path(x).resolve(strict=True)))
    parser.add_argument("--gedit", action="store_true", help="Capture the fixed Gedit profile on private X11.")
    parser.add_argument("--chromium-only", action="store_true", help="Use synthetic frames, not a Linux app.")
    parser.add_argument("--worker-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--worker-expires", action="store_true", help="Verify receiver cleanup after worker expiry.")
    parser.add_argument("--source-ends", action="store_true", help="Stop the synthetic source after video is visible.")
    parser.add_argument("--two-views", action="store_true", help="Test two isolated synthetic browser viewers.")
    parser.add_argument("--fixture-color", choices=("red", "blue"), default="red", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.gedit and (args.chromium_only or args.source_ends):
        parser.error("--gedit cannot be combined with synthetic source options")
    if args.source_ends and (not args.chromium_only or args.worker_expires):
        parser.error("--source-ends requires --chromium-only and cannot be combined with --worker-expires")
    if args.two_views:
        if not args.chromium_only or args.gedit or args.worker_fd is not None or args.worker_expires or args.source_ends:
            parser.error("--two-views requires only the --chromium-only mode")
        asyncio.run(asyncio.wait_for(smoke_isolated_views(args.chromium_executable), 52))
        return
    if args.worker_fd is not None:
        asyncio.run(_run_child(args.worker_fd, chromium_only=args.chromium_only, worker_expires=args.worker_expires,
                               source_ends=args.source_ends, gedit=args.gedit, fixture_color=args.fixture_color))
        return
    asyncio.run(asyncio.wait_for(smoke(
        args.chromium_executable, chromium_only=args.chromium_only, worker_expires=args.worker_expires,
        source_ends=args.source_ends, gedit=args.gedit,
    ), 52))


if __name__ == "__main__":
    main()
