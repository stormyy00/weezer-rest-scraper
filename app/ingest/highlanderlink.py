from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout
from bs4 import BeautifulSoup
from datetime import datetime
from typing import List, Dict, Optional, Tuple, Set
from dataclasses import dataclass, asdict
import logging
import re
import uuid
import asyncio
from functools import wraps

logger = logging.getLogger(__name__)


@dataclass
class DiscoveredOrg:
    """Scraped organization with social media links"""

    id: str
    name: str
    instagram_handle: Optional[str]  # Instagram handle if found
    socials: Dict[str, str]  # All social links
    profile_url: str
    category: Optional[str]
    logo_url: Optional[str]  # Organization logo/profile image
    bio: Optional[str]  # Organization description/bio
    discovered_at: str
    confidence: float  # Confidence in Instagram handle extraction
    status: str  # "pending", "approved", "rejected"

    def to_dict(self) -> Dict:
        return asdict(self)


def rate_limit(calls_per_second: float = 1.0):
    """Decorator to rate limit async function calls"""
    min_interval = 1.0 / calls_per_second
    last_called = [0.0]

    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            import time

            elapsed = time.time() - last_called[0]
            left_to_wait = min_interval - elapsed
            if left_to_wait > 0:
                await asyncio.sleep(left_to_wait)
            ret = await func(*args, **kwargs)
            last_called[0] = time.time()
            return ret

        return wrapper

    return decorator


class HighlanderLinkScraper:
    """Scrapes HighlanderLink for organization Instagram handles using Playwright"""

    def __init__(self):
        self.base_url = "https://highlanderlink.ucr.edu"

    @rate_limit(calls_per_second=0.5)  # 1 request every 2 seconds
    async def fetch_page(self, url: str, playwright_browser=None) -> Optional[str]:
        """
        Fetch a page using Playwright to handle JavaScript rendering

        Args:
            url: URL to fetch
            playwright_browser: Optional existing browser instance to reuse

        Returns:
            HTML content after JavaScript execution
        """
        max_retries = 3
        for attempt in range(max_retries):
            try:
                # If no browser provided, create a new playwright instance
                if playwright_browser is None:
                    async with async_playwright() as p:
                        browser = await p.chromium.launch(headless=True)
                        page = await browser.new_page()

                        # Set user agent
                        await page.set_extra_http_headers(
                            {
                                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
                            }
                        )

                        logger.debug(f"Navigating to {url}")
                        await page.goto(url, wait_until="networkidle", timeout=30000)

                        # Wait for content to load
                        await page.wait_for_timeout(
                            2000
                        )  # Give it 2 seconds for dynamic content

                        html = await page.content()
                        await browser.close()
                        return html
                else:
                    # Reuse existing browser
                    page = await playwright_browser.new_page()
                    await page.set_extra_http_headers(
                        {
                            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
                        }
                    )

                    logger.debug(f"Navigating to {url}")
                    await page.goto(url, wait_until="networkidle", timeout=30000)
                    await page.wait_for_timeout(2000)

                    html = await page.content()
                    await page.close()
                    return html

            except PlaywrightTimeout:
                logger.warning(
                    f"Timeout loading {url}, attempt {attempt + 1}/{max_retries}"
                )
                if attempt == max_retries - 1:
                    return None
                await asyncio.sleep(2**attempt)
            except Exception as e:
                logger.error(f"Error fetching {url}: {e}")
                if attempt == max_retries - 1:
                    return None
                await asyncio.sleep(2**attempt)
        return None

    def extract_org_links(self, html: str) -> List[str]:
        """
        Extract organization profile page links from listing page

        Returns:
            List of full URLs to org profile pages
        """
        soup = BeautifulSoup(html, "lxml")
        org_links = []

        # Strategy 1: Look for links with '/organization/' in path
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if "/organization/" in href and href not in org_links:
                # Make absolute URL
                if href.startswith("http"):
                    org_links.append(href)
                elif href.startswith("/"):
                    org_links.append(f"{self.base_url}{href}")
                else:
                    org_links.append(f"{self.base_url}/{href}")

        logger.info(f"Found {len(org_links)} organization profile links")
        return org_links

    def extract_social_links(self, html: str) -> Dict[str, str]:
        """
        Extract ALL social media links from HTML

        Returns:
            Dict mapping platform to URL/handle
        """
        soup = BeautifulSoup(html, "lxml")
        socials = {}

        # Find all anchor tags with href
        for link in soup.find_all("a", href=True):
            href = link["href"]

            # Instagram (keep handle as-is, including underscores)
            if "instagram.com" in href:
                match = re.search(r"instagram\.com/([^/\s?]+)", href)
                if match:
                    handle = match.group(1)
                    socials["instagram"] = (
                        handle  # Keep original handle with underscores
                    )

            # Twitter/X
            elif "twitter.com" in href or "x.com" in href:
                socials["twitter"] = href

            # Facebook
            elif "facebook.com" in href:
                socials["facebook"] = href

            # LinkedIn
            elif "linkedin.com" in href:
                socials["linkedin"] = href

            # Discord
            elif "discord.gg" in href or "discord.com" in href:
                socials["discord"] = href

            # TikTok
            elif "tiktok.com" in href:
                socials["tiktok"] = href

            # YouTube
            elif "youtube.com" in href or "youtu.be" in href:
                socials["youtube"] = href

            # GitHub
            elif "github.com" in href:
                socials["github"] = href

            # Email (mailto links)
            elif href.startswith("mailto:"):
                socials["email"] = href.replace("mailto:", "")

            # Website (catch-all for http/https that aren't social platforms)
            elif href.startswith("http") and "website" not in socials:
                # Filter out social media domains, highlanderlink, and contact form URLs
                if not any(
                    platform in href
                    for platform in [
                        "instagram",
                        "twitter",
                        "facebook",
                        "linkedin",
                        "discord",
                        "tiktok",
                        "youtube",
                        "github",
                        "highlanderlink",
                        "campuslabs.com",
                        "/contact",
                        "/engage/",
                    ]
                ):
                    socials["website"] = href

        return socials

    def extract_org_info(self, html: str, profile_url: str) -> DiscoveredOrg:
        """
        Extract organization information from profile page HTML

        Returns:
            DiscoveredOrg object with optional Instagram handle
        """
        soup = BeautifulSoup(html, "lxml")

        # Extract org name (typically in h1 or title)
        org_name = "Unknown"
        name_tag = soup.find("h1")
        if name_tag:
            org_name = name_tag.get_text(strip=True)
        else:
            # Fallback: try title tag
            title_tag = soup.find("title")
            if title_tag:
                org_name = title_tag.get_text(strip=True).replace(
                    " | HighlanderLink", ""
                )

        # Extract bio/description
        bio = None
        # Look for description/about section
        bio_patterns = ["description", "about", "summary", "mission"]
        for pattern in bio_patterns:
            bio_tag = soup.find(["p", "div"], class_=re.compile(pattern, re.I))
            if bio_tag:
                bio_text = bio_tag.get_text(strip=True)
                if len(bio_text) > 20:  # Ensure it's substantial
                    bio = bio_text
                    break

        # Fallback: look for first substantial paragraph
        if not bio:
            for p in soup.find_all("p"):
                text = p.get_text(strip=True)
                if len(text) > 50 and not any(
                    skip in text.lower() for skip in ["copyright", "terms", "privacy"]
                ):
                    bio = text
                    break

        # Extract category (if available)
        category = None
        # Look for common category indicators
        for tag in soup.find_all(
            ["span", "div"], class_=re.compile("category|type", re.I)
        ):
            category = tag.get_text(strip=True)
            break

        # Extract logo/profile image
        logo_url = None
        # Look for org logo in common patterns
        img_tag = soup.find("img", alt=re.compile(org_name, re.I))
        if img_tag and img_tag.get("src"):
            logo_url = img_tag["src"]
            # Make absolute URL if relative
            if logo_url.startswith("//"):
                logo_url = f"https:{logo_url}"
            elif logo_url.startswith("/"):
                logo_url = f"{self.base_url}{logo_url}"

        # Fallback: find any image in header/profile area
        if not logo_url:
            for img in soup.find_all("img", src=True):
                src = img["src"]
                # Look for profile/logo patterns in URL
                if any(
                    pattern in src.lower()
                    for pattern in ["logo", "profile", "avatar", "organization"]
                ):
                    logo_url = src
                    if logo_url.startswith("//"):
                        logo_url = f"https:{logo_url}"
                    elif logo_url.startswith("/"):
                        logo_url = f"{self.base_url}{logo_url}"
                    break

        # Extract all social links
        socials = self.extract_social_links(html)

        # Get Instagram handle and confidence
        instagram_handle = socials.get("instagram")
        confidence = 0.95 if instagram_handle else 0.0

        if not instagram_handle:
            logger.debug(f"No Instagram found for {org_name}")

        # Create DiscoveredOrg
        discovered_org = DiscoveredOrg(
            id=str(uuid.uuid4()),
            name=org_name,
            instagram_handle=instagram_handle,
            socials=socials,
            profile_url=profile_url,
            category=category,
            logo_url=logo_url,
            bio=bio,
            discovered_at=datetime.now().isoformat(),
            confidence=confidence,
            status="pending",
        )

        if instagram_handle:
            logger.info(
                f"Discovered: {org_name} (@{instagram_handle}) with {len(socials)} social links"
            )
        else:
            logger.info(
                f"Discovered: {org_name} (no Instagram) with {len(socials)} social links"
            )
        return discovered_org

    async def discover_instagram_handles(
        self, skip_profile_urls: Optional[Set[str]] = None
    ) -> List[DiscoveredOrg]:
        """
        Main entry point - discover all organizations

        Returns:
            List of DiscoveredOrg objects
        """
        logger.info("=== Starting HighlanderLink organization discovery ===")
        discovered_orgs = []
        skip_profile_urls = skip_profile_urls or set()

        # Use a single browser instance for all requests (more efficient)
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            logger.info("Browser launched")

            try:
                # Step 1: Fetch organizations listing page
                logger.info("Fetching organizations listing page...")
                listing_url = f"{self.base_url}/organizations"

                page = await browser.new_page()
                await page.set_extra_http_headers(
                    {
                        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
                    }
                )
                await page.goto(listing_url, wait_until="networkidle", timeout=30000)
                await page.wait_for_timeout(2000)

                # Step 2: Load all org links (click "Load More" or scroll)
                org_links: List[str] = []
                previous_count = -1
                max_links = 680

                while True:
                    listing_html = await page.content()
                    org_links = self.extract_org_links(listing_html)

                    if len(org_links) >= max_links:
                        org_links = org_links[:max_links]
                        logger.info("Reached max org link limit of 680")
                        break

                    if len(org_links) == previous_count:
                        load_more = page.locator("text=Load More").first
                        if await load_more.count() > 0 and await load_more.is_visible():
                            try:
                                await load_more.click()
                                await page.wait_for_timeout(2000)
                                continue
                            except Exception:
                                pass

                        await page.evaluate(
                            "window.scrollTo(0, document.body.scrollHeight)"
                        )
                        await page.wait_for_timeout(1500)

                        listing_html = await page.content()
                        org_links = self.extract_org_links(listing_html)
                        if len(org_links) == previous_count:
                            break
                    else:
                        previous_count = len(org_links)

                await page.close()

                if not org_links:
                    logger.warning("No organization profile links found")
                    return discovered_orgs

                logger.info(f"Found {len(org_links)} organization links")

                # Step 3: Fetch each org profile and extract info
                logger.info(f"Scraping {len(org_links)} organization profiles")
                for idx, org_url in enumerate(org_links, 1):
                    if org_url in skip_profile_urls:
                        logger.info(
                            f"[{idx}/{len(org_links)}] Skipping existing profile {org_url}"
                        )
                        continue

                    logger.info(f"[{idx}/{len(org_links)}] Scraping {org_url}")

                    profile_html = await self.fetch_page(
                        org_url, playwright_browser=browser
                    )
                    if not profile_html:
                        logger.warning(f"Failed to fetch profile: {org_url}")
                        continue

                    discovered_org = self.extract_org_info(profile_html, org_url)
                    if discovered_org:
                        discovered_orgs.append(discovered_org)

            finally:
                await browser.close()
                logger.info("Browser closed")

        logger.info(
            f"=== Discovery complete: {len(discovered_orgs)} orgs discovered ==="
        )
        return discovered_orgs


async def discover_instagram_handles(
    skip_profile_urls: Optional[Set[str]] = None,
) -> List[DiscoveredOrg]:
    """
    Main entry point for HighlanderLink scraping

    Returns:
        List of discovered organizations
    """
    scraper = HighlanderLinkScraper()
    return await scraper.discover_instagram_handles(skip_profile_urls=skip_profile_urls)
