import os
import asyncio
import requests
from playwright.async_api import async_playwright

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
FORCE_STATUS_ALERT = os.environ.get("FORCE_STATUS_ALERT", "0").strip() == "1"

# Direct IMAX 2D showtimes page for Dune: Part Three in Chennai on Dec 20, 2026
MOVIE_URL = (
    "https://in.bookmyshow.com/movies/chennai/"
    "dune-part-three-imax-2d/buytickets/ET00526290/20261220"
)

TARGET_VENUES = ["PALAZZO", "PHOENIX MARKET CITY"]
EVENING_KEYWORDS = ["04:", "05:", "06:", "07:", "08:", "09:", "10:", "11:"]
TARGET_ROWS = {"D", "E", "F", "G", "H", "I", "J", "K", "L"}


def send_telegram(message: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID environment variable.")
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


async def main() -> None:
    all_alerts = []
    checked_venues = set()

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
        page = await context.new_page()

        try:
            print(f"Opening {MOVIE_URL}...")
            await page.goto(MOVIE_URL, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(5000)

            page_title = await page.title()
            print(f"Page title: {page_title}")

            show_links = await page.locator(
                "a[data-session-id], a[href*='seat-layout']"
            ).all()
            print(f"Total showtime links found on page: {len(show_links)}")

            candidate_shows = []
            for link in show_links:
                show_text = (await link.inner_text()).strip().replace("\n", " ")
                href = await link.get_attribute("href") or ""
                venue_block = await link.evaluate(
                    "el => el.closest('li, div[class*=\"venue\"], div[class*=\"list\"]')?.innerText || ''"
                )
                venue_upper = venue_block.upper()
                matched_venue = next(
                    (v for v in TARGET_VENUES if v in venue_upper), None
                )

                if matched_venue:
                    checked_venues.add(matched_venue)
                    print(f"Matched venue [{matched_venue}] show: {show_text} -> {href}")
                    if (
                        any(t in show_text for t in EVENING_KEYWORDS)
                        and "PM" in show_text.upper()
                    ):
                        candidate_shows.append((matched_venue, show_text, href))

            print(f"Evening candidate shows to inspect: {len(candidate_shows)}")

            for venue_name, show_time, href in candidate_shows:
                if href.startswith("/"):
                    href = f"https://in.bookmyshow.com{href}"
                if not href:
                    continue

                try:
                    print(f"Checking seat map: {venue_name} @ {show_time}")
                    await page.goto(href, wait_until="domcontentloaded", timeout=60000)
                    await page.wait_for_timeout(4000)

                    select_btn = page.locator("text=/Select Seats/i").first
                    if await select_btn.is_visible():
                        await select_btn.click()
                        await page.wait_for_timeout(2500)

                    available_seats = await page.evaluate(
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
                    print(f"Available seats detected by row: {available_seats}")

                    open_middle_rows = {
                        r: count
                        for r, count in available_seats.items()
                        if r in TARGET_ROWS
                    }
                    if open_middle_rows:
                        row_summary = ", ".join(
                            f"Row {r} ({c} seats)"
                            for r, c in sorted(open_middle_rows.items())
                        )
                        all_alerts.append(
                            f"🎬 *{venue_name}* — `{show_time}`\n"
                            f"✅ Open: {row_summary}\n"
                            f"🔗 [Book Now]({href})"
                        )
                except Exception as exc:
                    print(f"Error inspecting show [{venue_name} @ {show_time}]: {exc}")

        except Exception as exc:
            print(f"Error loading movie page: {exc}")
        finally:
            await browser.close()

    if all_alerts:
        header = "🚨 *Dune: Part Three IMAX Middle Seats Opened!*\n\n"
        send_telegram(header + "\n\n".join(all_alerts))
    elif FORCE_STATUS_ALERT:
        venues_text = (
            ", ".join(sorted(checked_venues))
            if checked_venues
            else "none matched yet"
        )
        send_telegram(
            "ℹ️ *Dune: Part Three IMAX Check Complete*\n"
            "No middle-row seats (D–L) open yet.\n"
            f"Venues matched on page: `{venues_text}`"
        )
    else:
        print("Finished check: no target middle rows open yet.")


if __name__ == "__main__":
    asyncio.run(main())