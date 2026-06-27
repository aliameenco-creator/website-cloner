# 🌐 Website Cloner

Download an entire website to your machine so it runs **offline** — the exact
same HTML, CSS, fonts, images and JavaScript, with all links rewritten to work
locally. No API keys, no AI models. Pure Python automation.

It works two ways:

- **Fast HTTP mode** — best for static sites (blogs, docs, landing pages).
- **JavaScript render mode** — uses a headless Chrome browser (Playwright) to
  render React/Vue/Angular sites before saving, so dynamic content is captured.

You can use it through a **local web interface** (recommended) or the **command line**.

---

## 1. Install Python (one time)

Python is **not currently installed** on this machine. Install it first:

- **Easiest:** open the Microsoft Store, search "Python 3.12", and install it. **or**
- Download from <https://www.python.org/downloads/> and during install
  **tick "Add Python to PATH"**.

Verify it works — open a new PowerShell window and run:

```powershell
python --version
```

You should see something like `Python 3.12.x`. If it still says "Python was not
found", close and reopen the terminal, or restart.

---

## 2. Install the dependencies (one time)

In this project folder, run:

```powershell
pip install -r requirements.txt
```

If you want **JavaScript rendering**, also install the browser engine once:

```powershell
playwright install chromium
```

(You can skip this if you only clone static sites — the tool still works without it.)

---

## 3. Run the web interface (recommended)

```powershell
python app.py
```

Then open **http://127.0.0.1:5000** in your browser.

1. Paste the website URL.
2. Set **Max pages** (how many pages to crawl).
3. Tick **Render JavaScript** if the site is a modern web app.
4. Click **Clone Website** and watch the live progress.
5. When done, click **⬇ Download cloned site (.zip)**.

Unzip it and open `index.html` in any browser — the site runs fully offline.

---

## 4. Or use the command line

```powershell
# Basic clone (up to 200 pages, same domain only)
python cloner.py https://example.com

# Choose an output folder and page limit
python cloner.py https://example.com -o my_clone -n 50

# Render JavaScript-heavy sites
python cloner.py https://example.com --js

# Slow down to be polite to the server
python cloner.py https://example.com --delay 0.5
```

| Option              | Meaning                                            |
|---------------------|----------------------------------------------------|
| `-o, --output`      | Output folder (default `cloned_site`)              |
| `-n, --max-pages`   | Max number of pages to crawl (default 200)         |
| `--js`              | Render JavaScript with a headless browser          |
| `--all-domains`     | Follow links to other domains too (default: stay on the start domain) |
| `--delay`           | Seconds to wait between pages                       |

The cloned files appear in the output folder. Open `index.html` to browse offline.

---

## How it works

1. **Crawls** the site breadth-first starting from your URL, discovering all
   internal links up to the page limit.
2. **Downloads** every page plus its assets — stylesheets, scripts, images,
   fonts, icons, even assets referenced inside CSS (`url(...)`, `@import`) and
   `srcset` responsive images.
3. **Rewrites** every link and asset reference to a relative local path, so the
   saved copy is self-contained and works with no internet.

---

## Notes & tips

- Start with a small **Max pages** value to test, then raise it.
- Some sites block automated downloads or require login — those pages may fail
  (counted under "Errors"). Only clone sites you're allowed to.
- Heavily dynamic apps that load data from APIs after page load may not be
  perfectly captured — JS render mode helps, but truly app-like sites can't
  always be made fully static.
- Output folders are saved under `cloned_sites/` (web UI) or your chosen folder (CLI).

---

## Files

| File               | Purpose                                       |
|--------------------|-----------------------------------------------|
| `cloner.py`        | Core crawl + download + rewrite engine        |
| `app.py`           | Flask local web interface                     |
| `requirements.txt` | Python dependencies                           |
