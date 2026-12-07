# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright>=1.50", "imageio-ffmpeg>=0.6"]
# ///
"""Record the README demo GIF by driving the running app in a headless browser.

Run it against a fresh server so the Review screen shows only this run. Without an API key,
the offline demo server serves the real app with a scripted model (the UI says so):

    docker compose up -d warehouse appdb && uv run python -m analyst.seed --if-empty
    cd web && npm run build && cd ..
    uv run python -m tests.support.demo_server 8010
    uv run scripts/record_demo.py --url http://127.0.0.1:8010/    # writes docs/demo.gif

The first run may need `uv run --with playwright playwright install chromium`, or pass
`--channel msedge` (or `chrome`) to use an installed browser.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import Locator, Page, ViewportSize, sync_playwright

REPO = Path(__file__).resolve().parent.parent
VIEWPORT: ViewportSize = {"width": 1120, "height": 720}
TYPE_DELAY_MS = 28

# Headless recordings have no pointer, so draw one that follows the mouse and pulses on click.
CURSOR_JS = """
(() => {
  const install = () => {
    if (document.getElementById("__demo_cursor")) return;
    const c = document.createElement("div");
    c.id = "__demo_cursor";
    c.innerHTML = '<svg width="24" height="24" viewBox="0 0 24 24">'
      + '<path d="M4 2 L4 19 L8.5 14.5 L11.5 21.5 L14.5 20.2 L11.5 13.2 L18 13.2 Z"'
      + ' fill="#111" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    Object.assign(c.style, {position: "fixed", left: "0", top: "0", zIndex: "2147483647",
      pointerEvents: "none", transform: "translate(-100px, -100px)"});
    document.body.appendChild(c);
    addEventListener("mousemove", (e) => {
      c.style.transform = `translate(${e.clientX - 4}px, ${e.clientY - 2}px)`;
    }, true);
    addEventListener("mousedown", (e) => {
      const r = document.createElement("div");
      Object.assign(r.style, {position: "fixed", left: `${e.clientX - 16}px`,
        top: `${e.clientY - 16}px`, width: "32px", height: "32px", borderRadius: "50%",
        background: "rgba(47, 111, 235, 0.35)", zIndex: "2147483646", pointerEvents: "none",
        transition: "transform 0.45s ease-out, opacity 0.45s ease-out"});
      document.body.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = "scale(1.9)"; r.style.opacity = "0"; });
      setTimeout(() => r.remove(), 500);
    }, true);
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();
"""

# A turn is done when it shows an answer or a clarifying question and no Cancel button is up.
TURN_DONE_JS = """
(n) => {
  const visible = (el) => el.offsetParent !== null;
  const outcomes = [...document.querySelectorAll(".ask .answer, .ask .clarify")].filter(visible);
  const running = [...document.querySelectorAll("button")]
    .some((b) => b.textContent.trim() === "Cancel" && visible(b));
  return outcomes.length > n && !running;
}
"""
OUTCOMES_JS = """
() => [...document.querySelectorAll(".ask .answer, .ask .clarify")]
  .filter((el) => el.offsetParent !== null).length
"""


class Demo:
    def __init__(self, page: Page) -> None:
        self.page = page

    def hold(self, ms: int) -> None:
        self.page.wait_for_timeout(ms)

    def click(self, target: Locator) -> None:
        """Glide the pointer to the element, pause, click."""
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        assert box, "element is not visible"
        self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=18)
        self.hold(250)
        target.click()

    def type_into(self, field: Locator, text: str) -> None:
        self.click(field)
        field.fill("")
        field.press_sequentially(text, delay=TYPE_DELAY_MS)
        self.hold(300)

    def wait_turn(self, before: int) -> None:
        self.page.wait_for_function(TURN_DONE_JS, arg=before, timeout=60_000)

    def ask(self, question: str, read_ms: int = 2600) -> None:
        """Ask on the Ask screen and wait for the answer or a clarifying question."""
        before = self.page.evaluate(OUTCOMES_JS)
        self.type_into(self.page.locator("#question"), question)
        self.page.keyboard.press("Enter")
        self.wait_turn(before)
        self.hold(read_ms)

    def scroll(self, pixels: int, steps: int = 12) -> None:
        for _ in range(steps):
            self.page.mouse.wheel(0, pixels / steps)
            self.hold(45)

    def tab(self, name: str) -> None:
        self.click(
            self.page.get_by_role("navigation", name="Screens").get_by_role("link", name=name)
        )
        self.hold(700)


def run_script(demo: Demo, base_url: str) -> None:
    page = demo.page
    page.goto(base_url)
    page.locator("#name").wait_for()
    page.mouse.move(560, 420)
    demo.hold(1800)

    # Log in as the finance analyst, who sees every region.
    demo.type_into(page.locator("#name"), "Dana")
    demo.click(page.locator(".role-card.role-finance"))
    demo.click(page.get_by_role("button", name="Continue"))
    page.locator("#question").wait_for()
    demo.hold(1200)

    # A question: retrieval, validated SQL, a verified answer, a chart, then the evidence.
    demo.ask("Show month-end MRR for the last 12 months", read_ms=2400)
    page.mouse.move(VIEWPORT["width"] - 40, VIEWPORT["height"] / 2, steps=12)
    demo.scroll(420)
    demo.hold(2600)
    demo.scroll(420)
    demo.hold(2400)

    # An ambiguous term: the agent asks which revenue, and the choice continues the thread.
    demo.click(page.get_by_role("button", name="New thread"))
    demo.hold(500)
    demo.ask("What was our revenue last month?", read_ms=1800)
    before = page.evaluate(OUTCOMES_JS)
    demo.click(page.locator(".clarify button").first)
    demo.wait_turn(before)
    demo.hold(2600)

    # A brief becomes a report: planned sections, researched in parallel, then a summary.
    demo.tab("Reports")
    demo.type_into(page.locator("#brief"), "Monthly revenue review for November 2026")
    demo.click(page.locator("form.brief-form button[type=submit]"))
    page.get_by_role("link", name="Export HTML").wait_for(timeout=90_000)
    demo.hold(1800)
    page.mouse.move(VIEWPORT["width"] - 40, VIEWPORT["height"] / 2, steps=12)
    demo.scroll(480)
    demo.hold(2400)

    # Review: every run with its queries, rows, attempts, cost and latency.
    demo.tab("Review")
    run_link = page.locator(".review table.runs button.link", has_text="month-end MRR")
    run_link.wait_for()
    demo.hold(2600)
    demo.click(run_link)
    demo.hold(2200)
    page.mouse.move(VIEWPORT["width"] - 40, VIEWPORT["height"] / 2, steps=12)
    demo.scroll(420)
    demo.hold(2400)

    # The same question under two roles: row-level security in Postgres decides what exists.
    demo.tab("Ask")
    demo.click(page.get_by_role("button", name="New thread"))
    demo.ask("How many active accounts do we have by region?", read_ms=2200)
    demo.click(page.locator(".role-switch label", has_text="EMEA"))
    page.locator(".role-banner", has_text="EMEA").wait_for()
    demo.hold(900)
    demo.ask("How many active accounts do we have by region?", read_ms=3600)


def to_gif(video: Path, out: Path, width: int, fps: int) -> None:
    """A flat UI needs few colors; no dithering keeps text crisp and unchanged pixels identical
    between frames, which is most of the file size."""
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    graph = (
        f"fps={fps},scale={width}:-1:flags=lanczos,split[a][b];"
        "[a]palettegen=max_colors=64:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=none:diff_mode=rectangle"
    )
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(video)]
    cmd += ["-vf", graph, "-loop", "0", str(out)]
    # The bundled ffmpeg binary with an argument list (no shell); the paths are this script's own.
    subprocess.run(cmd, check=True)  # noqa: S603


def main() -> None:
    parser = argparse.ArgumentParser(description="Record the README demo GIF.")
    parser.add_argument("--url", default="http://127.0.0.1:8010/")
    parser.add_argument("--out", type=Path, default=REPO / "docs" / "demo.gif")
    parser.add_argument("--width", type=int, default=960, help="GIF width in pixels")
    parser.add_argument("--fps", type=int, default=8)
    parser.add_argument("--channel", default=None, help="installed browser, e.g. msedge")
    parser.add_argument("--keep-video", action="store_true", help="also save the .webm next to it")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel)
        context = browser.new_context(
            viewport=VIEWPORT,
            record_video_dir=tmp,
            record_video_size=VIEWPORT,
            color_scheme="light",
            timezone_id="America/New_York",
        )
        context.add_init_script(CURSOR_JS)
        page = context.new_page()
        try:
            run_script(Demo(page), args.url)
        finally:
            context.close()  # finishes writing the video
            browser.close()
        assert page.video
        video = Path(page.video.path())
        args.out.parent.mkdir(parents=True, exist_ok=True)
        to_gif(video, args.out, args.width, args.fps)
        if args.keep_video:
            shutil.copy(video, args.out.with_suffix(".webm"))
    print(f"wrote {args.out} ({args.out.stat().st_size / 1_000_000:.1f} MB)")


if __name__ == "__main__":
    main()
