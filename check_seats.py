import os
import re
import asyncio
from pathlib import Path
import requests
from playwright.async_api import async_playwright

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
FORCE_STATUS_ALERT = os.environ.get("FORCE_STATUS_ALERT", "0").strip() == "1"

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "").strip()
LINKS_ISSUE_NUMBER = os.environ.get("LINKS_ISSUE_NUMBER", "1").strip()
LINKS_FILE = Path(os.environ.get("LINKS_FILE", "links.txt"))

TARGET_ROWS = {"D", "E", "F", "G", "H", "I", "J", "K", "L"}
URL_PATTERN = re.compile(r"https?://\S+")


def extract_urls_from_text(text: str) -> list[str]:
    urls: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for match in URL_PATTERN.findall(line):
            cleaned = match.strip("<>()[]\"'")
            if cleaned and cleaned not in urls:
                urls.append(cleaned)
    return urls


def load_links() -> list[tuple[str, str]]:
    sources: list[tuple[str, str]] = []

    if GITHUB_REPOSITORY and LINKS_ISSUE_NUMBER:
        api_url = (
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/{LINKS_ISSUE_NUMBER}"
        )
        headers = {"Accept": "application/vnd.github+json"}
        if GITHUB_TOKEN:
            headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
        try:
            resp = requests.get(api_url, headers=headers, timeout=20)
            if resp.status_code == 200:
                issue_body = resp.json().get("body") or ""
                issue_urls = extract_urls_from_text(issue_body)
                for idx, url in enumerate(issue_urls, start=1):
                    sources.append((f"Issue#{LINKS_ISSUE_NUMBER}#{idx}", url))
                print(
                    f"Loaded {len(issue_urls)} link(s) from GitHub Issue #{LINKS_ISSUE_NUMBER}."
                )
            else:
                print(
                    f"Could not read GitHub Issue #{LINKS_ISSUE_NUMBER}: "
                    f"HTTP {resp.status_code} | {resp.text[:200]}"
                )
        except Exception as exc:
            print(f"Error fetching GitHub Issue #{LINKS_ISSUE_NUMBER}: {exc}")

    if not sources and LINKS_FILE.exists():
        file_urls = extract_urls_from_text(LINKS_FILE.read_text(encoding="utf-8"))
        for idx, url in enumerate(file_urls, start=1):
            sources.append((f"{LINKS_FILE.name}#{idx}", url))

    return sources


def send_telegram(message: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")
        return

    api_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        resp = requests.post(
            api_url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "parse_mode": "Markdown",
            },
            timeout=15,
        )
        print(f"Telegram API status: {resp.status_code} | Response: {resp.text}")
    except Exception as exc:
        print(f"Failed to send Telegram message: {exc}")


async def scan_seat_layout(page) -> dict[str, int]:
    select_btn = page.locator("text=/Select Seats/i").first
    if await select_btn.is_visible():
        await select_btn.click()
        await page.wait_for_timeout(2500)

    return await page.evaluate(
        """() => {
            const found = {};
            const rows = document.querySelectorAll('tr, div[class*="seatRow"]');
            rows.forEach(row => {
                const rowLabelEl = row.querySelector('td:first-child, div[class*="rowName"]');
                const rowLetter = rowLabelEl ? rowLabelEl.innerText.trim().toUpperCase() : '';
                if (/^[A-Z]{1,2}$/.test(rowLetter)) {
                    const open = row.querySelectorAll('a._available, div[class*="available"]:not([class*="unavailable"])');
                    if (open.length > 0) {
                        found[rowLetter] = open.length;
                    }
                }
            });
            return found;
        }"""
    )


async def check_single_link(page, source_label: str, url: str) -> dict:
    print(f"Checking {source_label}: {url}")
    await page.goto(url, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(5000)

    title = (await page.title()).strip()
    body_text = await page.inner_text("body")
    print(f"[{source_label}] Page title: {title}")

    if (
        "JUST A MOMENT" in title.upper()
        or "ATTENTION REQUIRED" in title.upper()
        or "ACCESS DENIED" in title.upper()
        or "CLOUDFLARE" in body_text.upper()
    ):
        return {
            "status": "blocked",
            "source_label": source_label,
            "url": url,
            "title": title,
        }

    available_seats = await scan_seat_layout(page)
    if available_seats:
        open_middle = {r: c for r, c in available_seats.items() if r in TARGET_ROWS}
        return {
            "status": "checked",
            "source_label": source_label,
            "url": page.url,
            "title": title,
            "shows": [
                {
                    "label": "Current Seat Map",
                    "url": page.url,
                    "open_middle": open_middle,
                    "all_open": available_seats,
                }
            ],
        }

    show_entries = await page.evaluate(
        """() => {
            const items = [];
            const seen = new Set();
            const els = document.querySelectorAll('a[href*="seat-layout"], a[data-session-id], a, button');
            els.forEach(el => {
                const href = el.getAttribute('href') || '';
                const text = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                const isShow = href.includes('seat-layout') || el.hasAttribute('data-session-id') || /^(0?[1-9]|1[0-2]):[0-5][0-9]\\s*(AM|PM)/i.test(text);
                if (!isShow) return;
                const key = `${text}|${href}`;
                if (seen.has(key)) return;
                seen.add(key);
                items.push({ label: text || 'Show', href });
            });
            return items;
        }"""
    )

    inspected_shows = []
    for item in show_entries:
        href = item["href"]
        label = item["label"]
        if not href:
            continue
        full_url = f"https://in.bookmyshow.com{href}" if href.startswith("/") else href
        try:
            await page.goto(full_url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(3500)
            seats = await scan_seat_layout(page)
            if seats:
                open_middle = {r: c for r, c in seats.items() if r in TARGET_ROWS}
                inspected_shows.append(
                    {
                        "label": label,
                        "url": page.url,
                        "open_middle": open_middle,
                        "all_open": seats,
                    }
                )
        except Exception as exc:
            print(f"[{source_label}] Error checking show '{label}': {exc}")

    return {
        "status": "checked",
        "source_label": source_label,
        "url": url,
        "title": title,
        "shows": inspected_shows,
    }


async def main() -> None:
    active_links = load_links()
    if not active_links:
        print("No links found in the configured GitHub Issue.")
        return

    results = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = await context.new_page()

        for source_label, url in active_links:
            try:
                res = await check_single_link(page, source_label, url)
                results.append(res)
            except Exception as exc:
                print(f"[{source_label}] Fatal error: {exc}")
                results.append(
                    {
                        "status": "error",
                        "source_label": source_label,
                        "url": url,
                        "error": str(exc)[:120],
                    }
                )

        await browser.close()

    any_alert_sent = False

    for res in results:
        if res["status"] != "checked":
            continue
        matching_shows = [s for s in res.get("shows", []) if s["open_middle"]]
        if matching_shows:
            lines = [
                f"🚨 *Middle Seats (D–L) Open — {res['source_label']}*",
                f"Page: {res['title']}",
                "",
            ]
            for s in matching_shows:
                row_summary = ", ".join(
                    f"Row {r} ({c} seats)" for r, c in sorted(s["open_middle"].items())
                )
                lines.append(f"🎬 *{s['label']}*")
                lines.append(f"✅ Open: {row_summary}")
                lines.append(f"🔗 [Open Booking Page]({s['url']})")
                lines.append("")
            send_telegram("\n".join(lines).strip())
            any_alert_sent = True

    if not any_alert_sent and FORCE_STATUS_ALERT:
        for res in results:
            source_label = res["source_label"]
            if res["status"] == "blocked":
                send_telegram(
                    f"⚠️ *{source_label} — Blocked by Cloudflare*\n"
                    f"Title: `{res['title']}`\n"
                    f"URL: {res['url']}"
                )
            elif res["status"] == "error":
                send_telegram(
                    f"❌ *{source_label} — Check Error*\n"
                    f"`{res['error']}`\n"
                    f"URL: {res['url']}"
                )
            else:
                shows_count = len(res.get("shows", []))
                send_telegram(
                    f"ℹ️ *{source_label} — Checked (No D–L Rows Open)*\n"
                    f"Title: `{res['title']}`\n"
                    f"Seat maps inspected: {shows_count}\n"
                    f"URL: {res['url']}"
                )


if __name__ == "__main__":
    asyncio.run(main())
