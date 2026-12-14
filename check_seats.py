import os
import re
import asyncio
import requests
from playwright.async_api import async_playwright

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

# Target URLs for Chennai on Dec 20, 2026
# Movie code for Dune: Part Three is ET00526290
TARGETS = [
    {
        "name": "PVR Palazzo (Nexus Vijaya Mall)",
        "url": "https://in.bookmyshow.com/cinemas/chennai/pvr-palazzo-the-nexus-vijaya-mall/buytickets/PVPZ/20261220",
    },
    {
        "name": "INOX LUXE (Phoenix Market City)",
        "url": "https://in.bookmyshow.com/cinemas/chennai/inox-luxe-phoenix-market-city-velachery/buytickets/INPR/20261220",
    },
]

# Evening hours (4:00 PM to 11:30 PM) and ideal middle rows
EVENING_KEYWORDS = ["04:", "05:", "06:", "07:", "08:", "09:", "10:", "11:"]
TARGET_ROWS = {"D", "E", "F", "G", "H", "I", "J", "K", "L"}


def send_telegram(message: str):
    api_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    requests.post(
        api_url,
        json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "Markdown"},
        timeout=15,
    )


async def check_venue(page, venue: dict) -> list[str]:
    alerts = []
    await page.goto(venue["url"], wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(4000)

    # Locate Dune: Part Three IMAX 2D showtime links
    show_links = await page.locator("a[href*='ET00526290'], a[data-session-id]").all()

    candidate_shows = []
    for link in show_links:
        text = (await link.inner_text()).strip()
        href = await link.get_attribute("href") or ""
        parent_text = await link.evaluate(
            "el => el.closest('li, div[class*=\"list\"]')?.innerText || ''"
        )
        if "DUNE" in parent_text.upper() and "IMAX" in parent_text.upper():
            if any(t in text for t in EVENING_KEYWORDS) and "PM" in text.upper():
                candidate_shows.append((text.splitlines()[0], href))

    for show_time, href in candidate_shows:
        if href.startswith("/"):
            href = f"https://in.bookmyshow.com{href}"
        if not href:
            continue

        await page.goto(href, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3500)

        # Dismiss "How many seats?" popup if present by clicking Select Seats
        select_btn = page.locator("text=/Select Seats/i").first
        if await select_btn.is_visible():
            await select_btn.click()
            await page.wait_for_timeout(2000)

        # Scan available seats and match their row letters
        available_seats = await page.evaluate(
            """() => {
                const found = {};
                // BookMyShow marks available seats with _available class or data-seat-status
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

        open_middle_rows = {
            r: count for r, count in available_seats.items() if r in TARGET_ROWS
        }
        if open_middle_rows:
            row_summary = ", ".join(
                f"Row {r} ({c} seats)" for r, c in sorted(open_middle_rows.items())
            )
            alerts.append(
                f"🎬 *{venue['name']}* — `{show_time}`\n✅ Open: {row_summary}\n🔗 [Book Now]({href})"
            )

    return alerts


async def main():
    all_alerts = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
        )
        page = await context.new_page()

        for venue in TARGETS:
            try:
                venue_alerts = await check_venue(page, venue)
                all_alerts.extend(venue_alerts)
            except Exception as e:
                print(f"Error checking {venue['name']}: {e}")

        await browser.close()

    if all_alerts:
        header = "🚨 *Dune: Part Three IMAX Middle Seats Opened!*\n\n"
        send_telegram(header + "\n\n".join(all_alerts))
    else:
        print("No middle rows open yet.")


if __name__ == "__main__":
    asyncio.run(main())