"""
Website cloner core engine.

Downloads an entire website (HTML pages + CSS, JS, images, fonts) to a local
folder so it can be browsed offline as an exact copy. All links and asset
references are rewritten to point at the locally saved files.

No API keys, no AI models -- pure Python automation.

Two fetch modes:
  - "requests" (fast): plain HTTP, good for static sites.
  - "browser"  (Playwright): renders JavaScript first, good for React/Vue/etc.
"""

import os
import re
import time
import queue
import threading
from urllib.parse import urljoin, urlparse, urldefrag, unquote

import requests
from bs4 import BeautifulSoup

# Playwright is optional -- only needed for the "browser" render mode.
try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_AVAILABLE = True
except Exception:
    PLAYWRIGHT_AVAILABLE = False


# Map a response Content-Type to a sensible file extension, so assets served
# from extension-less URLs (image optimizers, CDNs, APIs) are saved correctly.
CONTENT_TYPE_EXT = {
    "text/html": ".html",
    "text/css": ".css",
    "text/javascript": ".js",
    "application/javascript": ".js",
    "application/x-javascript": ".js",
    "application/json": ".json",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/svg+xml": ".svg",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
    "font/woff": ".woff",
    "font/woff2": ".woff2",
    "font/ttf": ".ttf",
    "font/otf": ".otf",
    "application/font-woff": ".woff",
    "application/font-woff2": ".woff2",
    "application/vnd.ms-fontobject": ".eot",
    "video/mp4": ".mp4",
    "audio/mpeg": ".mp3",
}

# Extensions we recognise as already-valid, so we don't double-append.
KNOWN_EXTS = set(CONTENT_TYPE_EXT.values()) | {
    ".htm", ".jpeg", ".ico", ".eot", ".mp4", ".mp3", ".woff", ".woff2", ".ttf", ".otf",
}

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}

# Tags whose listed attribute points at a resource we want to download.
ASSET_ATTRS = {
    "img": ["src", "data-src", "srcset"],
    "script": ["src"],
    "link": ["href"],
    "source": ["src", "srcset"],
    "video": ["src", "poster"],
    "audio": ["src"],
    "iframe": ["src"],
    "embed": ["src"],
    "object": ["data"],
    "track": ["src"],
    "use": ["href", "xlink:href"],
}


def _safe_log(callback, message):
    """Send a progress message to the optional callback, never crash on it."""
    if callback:
        try:
            callback(message)
        except Exception:
            pass


class WebsiteCloner:
    def __init__(
        self,
        start_url,
        output_dir,
        max_pages=200,
        same_domain_only=True,
        render_js=False,
        delay=0.0,
        log_callback=None,
    ):
        self.start_url = start_url.strip()
        if not self.start_url.startswith(("http://", "https://")):
            self.start_url = "https://" + self.start_url

        parsed = urlparse(self.start_url)
        self.scheme = parsed.scheme
        self.root_domain = parsed.netloc

        self.output_dir = output_dir
        self.max_pages = max_pages
        self.same_domain_only = same_domain_only
        self.render_js = render_js and PLAYWRIGHT_AVAILABLE
        self.delay = delay
        self.log = lambda m: _safe_log(log_callback, m)

        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

        # url -> local relative path, for everything we've saved or queued.
        self.url_to_local = {}
        self.visited_pages = set()
        self.downloaded_assets = set()
        self.page_count = 0

        # Stats surfaced to the UI.
        self.stats = {"pages": 0, "assets": 0, "errors": 0}

        # Playwright handles, lazily started.
        self._pw = None
        self._browser = None

    # ----------------------------------------------------------------- helpers

    def _same_site(self, url):
        return urlparse(url).netloc == self.root_domain

    def _is_http(self, url):
        return url.startswith(("http://", "https://"))

    def _local_path_for(self, url, is_page=False, content_type=None):
        """Map a remote URL to a deterministic local file path.

        content_type (when known, from the HTTP response) decides the file
        extension for extension-less URLs -- crucial for image optimizers and
        CDN endpoints like Next.js /_next/image?url=... which return real images.
        """
        if url in self.url_to_local:
            return self.url_to_local[url]

        parsed = urlparse(url)
        path = unquote(parsed.path)

        # Directory-style URLs ("/", "/blog/") become index.html files.
        if path.endswith("/") or path == "":
            path = path + "index.html"

        # Pages without an extension get .html so the browser opens them.
        if is_page:
            root, ext = os.path.splitext(path)
            if ext == "" or ext not in (".html", ".htm"):
                path = path + "/index.html" if not path.endswith("/") else path + "index.html"
                path = path.replace("//", "/")
                if not path.endswith(".html"):
                    path = root + ".html"

        # Decide the extension for assets from the real Content-Type when the
        # URL path doesn't already carry a recognised one.
        type_ext = ""
        if not is_page and content_type:
            root, ext = os.path.splitext(path)
            if ext.lower() not in KNOWN_EXTS:
                type_ext = CONTENT_TYPE_EXT.get(content_type, "")

        # Preserve the query string in the filename so ?v=2 / ?w=128 variants differ.
        if parsed.query:
            root, ext = os.path.splitext(path)
            safe_q = re.sub(r"[^A-Za-z0-9_-]+", "_", parsed.query)[:60]
            fallback = ".html" if is_page else ""
            path = f"{root}__{safe_q}{type_ext or ext or fallback}"
        elif type_ext:
            path = path + type_ext

        # Sanitize each path segment for the local filesystem.
        segments = [s for s in path.split("/") if s not in ("", ".", "..")]
        segments = [re.sub(r'[<>:"|?*\\]+', "_", s) for s in segments]
        if not segments:
            segments = ["index.html"]

        # Files from other domains go under _external/<domain>/ to avoid clashes.
        if parsed.netloc and parsed.netloc != self.root_domain:
            domain_dir = re.sub(r'[<>:"|?*\\/]+', "_", parsed.netloc)
            segments = ["_external", domain_dir] + segments

        local = os.path.join(*segments)
        self.url_to_local[url] = local
        return local

    def _relative_link(self, from_local, to_local):
        """Relative path from one saved file to another, for href rewriting."""
        from_dir = os.path.dirname(os.path.join(self.output_dir, from_local))
        target = os.path.join(self.output_dir, to_local)
        rel = os.path.relpath(target, from_dir)
        return rel.replace(os.sep, "/")

    def _write_file(self, local_path, content, binary=False):
        full = os.path.join(self.output_dir, local_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        mode = "wb" if binary else "w"
        if binary:
            with open(full, mode) as f:
                f.write(content)
        else:
            with open(full, mode, encoding="utf-8", errors="ignore") as f:
                f.write(content)

    # --------------------------------------------------------------- fetching

    def _start_browser(self):
        if self._browser is None:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)

    def _stop_browser(self):
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._browser = None
        self._pw = None

    def _fetch_page(self, url):
        """Return (html_text, final_url) or (None, url) on failure."""
        if self.render_js:
            try:
                self._start_browser()
                page = self._browser.new_page(user_agent=DEFAULT_HEADERS["User-Agent"])
                page.goto(url, wait_until="networkidle", timeout=30000)
                html = page.content()
                final = page.url
                page.close()
                return html, final
            except Exception as e:
                self.log(f"  [browser error] {url} -> {e}")
                self.stats["errors"] += 1
                return None, url
        else:
            try:
                r = self.session.get(url, timeout=20)
                ctype = r.headers.get("Content-Type", "")
                if "text/html" not in ctype and "<html" not in r.text[:1000].lower():
                    return None, r.url
                return r.text, r.url
            except Exception as e:
                self.log(f"  [fetch error] {url} -> {e}")
                self.stats["errors"] += 1
                return None, url

    def _download_asset(self, url, referer_local):
        """Download a binary/text asset and return its local path (or None)."""
        url, _ = urldefrag(url)
        if not self._is_http(url):
            return None
        if url in self.downloaded_assets:
            return self.url_to_local.get(url)

        try:
            r = self.session.get(url, timeout=20)
            r.raise_for_status()
            content_type = r.headers.get("Content-Type", "").split(";")[0].strip().lower()

            # Pick the local path using the REAL content type, so e.g. the
            # Next.js image optimizer (/_next/image?url=...) -> .webp/.png, not .html.
            local = self._local_path_for(url, is_page=False, content_type=content_type)

            # CSS files may reference further assets (url(...), @import) -> recurse.
            if "text/css" in content_type or local.endswith(".css"):
                rewritten = self._process_css(r.text, url, local)
                self._write_file(local, rewritten, binary=False)
            else:
                self._write_file(local, r.content, binary=True)

            self.downloaded_assets.add(url)
            self.stats["assets"] += 1
            self.log(f"  asset: {url}")
            return local
        except Exception as e:
            self.log(f"  [asset error] {url} -> {e}")
            self.stats["errors"] += 1
            return None

    def _process_css(self, css_text, css_url, css_local):
        """Download url(...) and @import targets inside a stylesheet, rewrite refs."""
        url_pattern = re.compile(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)")
        import_pattern = re.compile(r"""@import\s+['\"]([^'\"]+)['\"]""")

        def resolve_and_replace(match, is_import=False):
            ref = match.group(1).strip()
            if ref.startswith("data:") or ref.startswith("#"):
                return match.group(0)
            abs_url = urljoin(css_url, ref)
            asset_local = self._download_asset(abs_url, css_local)
            if not asset_local:
                return match.group(0)
            rel = self._relative_link(css_local, asset_local)
            return f'@import "{rel}";' if is_import else f"url({rel})"

        css_text = import_pattern.sub(lambda m: resolve_and_replace(m, True), css_text)
        css_text = url_pattern.sub(lambda m: resolve_and_replace(m, False), css_text)
        return css_text

    # ------------------------------------------------------------- page logic

    def _extract_links(self, soup, base_url):
        """All same-scope <a> hrefs that are HTML pages worth crawling."""
        links = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if href.startswith(("mailto:", "tel:", "javascript:", "#", "data:")):
                continue
            abs_url = urljoin(base_url, href)
            abs_url, _ = urldefrag(abs_url)
            if not self._is_http(abs_url):
                continue
            if self.same_domain_only and not self._same_site(abs_url):
                continue
            # Skip obvious non-HTML downloads.
            ext = os.path.splitext(urlparse(abs_url).path)[1].lower()
            if ext in (".zip", ".pdf", ".jpg", ".png", ".gif", ".mp4", ".mp3",
                       ".svg", ".webp", ".doc", ".docx", ".xls", ".xlsx"):
                continue
            links.append(abs_url)
        return links

    def _process_page(self, url, html, page_local):
        """Download a page's assets, rewrite all references, save it, return new links."""
        soup = BeautifulSoup(html, "lxml")

        # Download tag-based assets and rewrite their attributes.
        for tag_name, attrs in ASSET_ATTRS.items():
            for tag in soup.find_all(tag_name):
                # Skip <a> -- those are crawled as pages, handled separately.
                for attr in attrs:
                    if not tag.has_attr(attr):
                        continue
                    value = tag[attr].strip()

                    # srcset holds multiple "url size" entries separated by commas.
                    if attr == "srcset":
                        new_parts = []
                        for part in value.split(","):
                            chunk = part.strip().split(" ")
                            if not chunk or not chunk[0]:
                                continue
                            abs_url = urljoin(url, chunk[0])
                            asset_local = self._download_asset(abs_url, page_local)
                            if asset_local:
                                rel = self._relative_link(page_local, asset_local)
                                chunk[0] = rel
                            new_parts.append(" ".join(chunk))
                        tag[attr] = ", ".join(new_parts)
                        continue

                    if value.startswith(("data:", "javascript:", "#", "mailto:", "tel:")):
                        continue

                    # Only download <link> that are real assets (css/icons/fonts).
                    if tag_name == "link":
                        rel = " ".join(tag.get("rel", [])).lower()
                        if not any(k in rel for k in
                                   ("stylesheet", "icon", "preload", "manifest", "apple-touch")):
                            continue

                    abs_url = urljoin(url, value)
                    asset_local = self._download_asset(abs_url, page_local)
                    if asset_local:
                        tag[attr] = self._relative_link(page_local, asset_local)

        # Inline <style> blocks may also reference assets.
        for style in soup.find_all("style"):
            if style.string:
                style.string.replace_with(self._process_css(style.string, url, page_local))

        # Inline style="..." attributes with url(...).
        for tag in soup.find_all(style=True):
            tag["style"] = self._process_css(tag["style"], url, page_local)

        # Rewrite internal page links to point at their local files.
        new_links = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if href.startswith(("mailto:", "tel:", "javascript:", "#", "data:")):
                continue
            abs_url = urljoin(url, href)
            abs_url, frag = urldefrag(abs_url)
            if not self._is_http(abs_url):
                continue

            in_scope = (not self.same_domain_only) or self._same_site(abs_url)
            ext = os.path.splitext(urlparse(abs_url).path)[1].lower()
            is_html_like = ext in ("", ".html", ".htm", ".php", ".asp", ".aspx")

            if in_scope and is_html_like:
                target_local = self._local_path_for(abs_url, is_page=True)
                rel = self._relative_link(page_local, target_local)
                a["href"] = rel + (("#" + frag) if frag else "")
                new_links.append(abs_url)
            # Out-of-scope links are left as absolute URLs (still clickable online).

        self._write_file(page_local, str(soup), binary=False)
        self.stats["pages"] += 1
        return new_links

    # ------------------------------------------------------------------- run

    def clone(self):
        """Breadth-first crawl from the start URL. Returns the stats dict."""
        os.makedirs(self.output_dir, exist_ok=True)
        self.log(f"Starting clone of {self.start_url}")
        self.log(f"Mode: {'JS browser render' if self.render_js else 'fast HTTP'}")
        self.log(f"Output: {self.output_dir}")

        q = queue.Queue()
        q.put(self.start_url)
        self.visited_pages.add(self.start_url)
        # Register the start page's local path up front.
        self._local_path_for(self.start_url, is_page=True)

        try:
            while not q.empty() and self.page_count < self.max_pages:
                url = q.get()
                self.page_count += 1
                self.log(f"[{self.page_count}/{self.max_pages}] page: {url}")

                html, final_url = self._fetch_page(url)
                if html is None:
                    continue

                page_local = self._local_path_for(url, is_page=True)
                new_links = self._process_page(url, html, page_local)

                for link in new_links:
                    if link not in self.visited_pages and len(self.visited_pages) < self.max_pages:
                        self.visited_pages.add(link)
                        q.put(link)

                if self.delay:
                    time.sleep(self.delay)
        finally:
            if self.render_js:
                self._stop_browser()

        self.log(
            f"Done. Pages: {self.stats['pages']}, "
            f"Assets: {self.stats['assets']}, Errors: {self.stats['errors']}"
        )
        return self.stats


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Clone an entire website for offline use.")
    parser.add_argument("url", help="The website URL to clone")
    parser.add_argument("-o", "--output", default="cloned_site", help="Output directory")
    parser.add_argument("-n", "--max-pages", type=int, default=200, help="Max pages to crawl")
    parser.add_argument("--js", action="store_true", help="Render JavaScript with a headless browser")
    parser.add_argument("--all-domains", action="store_true", help="Follow links to other domains too")
    parser.add_argument("--delay", type=float, default=0.0, help="Delay between pages (seconds)")
    args = parser.parse_args()

    cloner = WebsiteCloner(
        start_url=args.url,
        output_dir=args.output,
        max_pages=args.max_pages,
        same_domain_only=not args.all_domains,
        render_js=args.js,
        delay=args.delay,
        log_callback=lambda m: print(m),
    )
    cloner.clone()
