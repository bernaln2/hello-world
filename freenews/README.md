# freenews — Google News, free articles only

Pulls Google News' public RSS feeds and drops paywalled publishers. If the lead story is paywalled, it swaps in a free outlet covering the same story.

```bash
python3 freenews.py                              # builds freenews.html
python3 freenews.py -q "Phoenix rentals" -q "cap rates" --when 7d
python3 freenews.py --allow-metered              # keep soft paywalls (Forbes, MarketWatch…)
python3 freenews.py --json out.json              # machine-readable output
```

- **feeds.json**: sections. Types: `top`, `topic` (BUSINESS, TECHNOLOGY, NATION, WORLD, SCIENCE, HEALTH, SPORTS, ENTERTAINMENT), `search` (any Google News query, with `when`: 1h/1d/7d).
- **paywalls.txt**: `[hard]` sites are always blocked; `[metered]` sites are blocked unless you pass `--allow-metered`.
- Auto-refresh with cron: `*/30 * * * * cd ~/freenews && python3 freenews.py`
- Python 3.9+ standard library only. No API keys.

## On your phone (auto-updating)
GitHub Actions rebuilds the page every 30 min and hosts it on GitHub Pages:
1. Merge this branch into `master` (GitHub only runs scheduled jobs from the default branch).
2. Repo → Settings → Pages → Source: **GitHub Actions**.
3. Actions tab → freenews → **Run workflow** to do the first build.
4. Open https://bernaln2.github.io/hello-world/ on your phone → Share → **Add to Home Screen**.
