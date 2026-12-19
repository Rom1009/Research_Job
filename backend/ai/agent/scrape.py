import asyncio
import random
import re

import httpx
from bs4 import BeautifulSoup
from fake_useragent import UserAgent

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
JD_DELAY = (1.5, 3.5)          # nghỉ giữa các JD (giây)
PAGE_DELAY = 2                 # nghỉ giữa các trang
RETRY_STATUS = {429, 503, 999}  # bị giới hạn / chặn tạm thời -> thử lại


def extract_job_id(job_url: str) -> str | None:
    m = re.search(r"-(\d+)(?:/|\?|$)", job_url) or re.search(r"/view/(\d+)", job_url)
    return m.group(1) if m else None


async def _get(client: httpx.AsyncClient, url: str, params: dict | None = None, retries: int = 3):
    """GET có backoff khi bị 429/999. Trả về response hoặc None nếu hết lượt thử."""
    for attempt in range(retries):
        try:
            r = await client.get(url, params=params)
        except httpx.HTTPError as e:
            print(f"  network error: {e}")
            await asyncio.sleep(2 ** attempt)
            continue
        if r.status_code in RETRY_STATUS:
            print(f"  bị giới hạn ({r.status_code}), thử lại sau {2 * 2 ** attempt}s")
            await asyncio.sleep(2 * 2 ** attempt)
            continue
        return r
    return None


async def get_job_description(client: httpx.AsyncClient, job_id: str) -> str | None:
    """Trả về text JD, hoặc None nếu không lấy được (KHÔNG trả chuỗi lỗi như thể là JD)."""
    r = await _get(client, DETAIL_URL.format(job_id=job_id))
    if r is None or r.status_code != 200:
        return None
    tag = BeautifulSoup(r.text, "html.parser").find("div", class_="description__text")
    if not tag:
        return None
    text = tag.get_text(separator="\n", strip=True)
    return text or None


async def scrape_linkedin_job(keywords: str, location: str, filter_level: str | None = None,
                              max_pages: int = 1) -> list[dict]:
    headers = {
        "User-Agent": UserAgent().random,
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.linkedin.com/",
    }
    jobs: list[dict] = []

    async with httpx.AsyncClient(headers=headers, timeout=20.0) as client:
        for page in range(max_pages):
            params = {"keywords": keywords, "location": location, "start": page * 25}
            if filter_level:
                params["f_E"] = filter_level
            print(f"[{keywords}] trang {page + 1}")

            r = await _get(client, SEARCH_URL, params)
            if r is None or r.status_code != 200:
                print(f"[{keywords}] dừng: {None if r is None else r.status_code}")
                break

            cards = BeautifulSoup(r.text, "html.parser").find_all("li")
            if not cards:
                break

            for card in cards:
                title = card.find("h3", class_="base-search-card__title")
                company = card.find("h4", class_="base-search-card__subtitle")
                loc = card.find("span", class_="job-search-card__location")
                link = card.find("a", class_="base-card__full-link")
                if not (title and company and link):
                    continue

                url = link["href"].split("?")[0]          # bỏ tham số tracking
                job_id = extract_job_id(url)
                if not job_id:
                    continue

                description = await get_job_description(client, job_id)
                await asyncio.sleep(random.uniform(*JD_DELAY))
                if description is None:                    # lỗi thì bỏ qua JD này
                    print(f"  bỏ qua JD {job_id}")
                    continue

                jobs.append({
                    "job_id": job_id,
                    "title": title.get_text(strip=True),
                    "company": company.get_text(strip=True),
                    "location": loc.get_text(strip=True) if loc else None,
                    "url": url,
                    "description": description,
                })
            await asyncio.sleep(PAGE_DELAY)

    return jobs