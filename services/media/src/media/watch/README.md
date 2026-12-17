# media.watch: teach the model by watching real Shorts

Until now the virality model had only read titles and captions. This package makes Claude watch the
videos, learn what separates a creator's breakout from their flop, and then tests, on creators it never
learned from, whether a judge that watches can tell the two apart better than a coin flip.

## Pipeline

1. `media-watch pairs` picks, per creator in the YouTube corpus DB, their strongest hit (>= 2x the creator's
   median views) and a flop (<= 0.5x) posted within 90 days at similar length and at least 14 days old.
   Creators are split by hash into `train` (learn from) and `test` (held out).
2. `media-watch ids --offset N --limit M` prints the video ids to capture.
3. `capture.js` runs in a real browser tab on youtube.com (we use the Claude desktop app's built-in
   browser; cloud sessions cannot reach YouTube). Paste it into the page, then
   `__watchRun(ids, {workers: 2, batch: 10})`. For each Short it records 16 frames (every 0.5 s for the
   first 3 s, then spread to the end), a visual-change series for cut detection, an audio series
   (loudness, spectral centroid, flatness) captured at 3x playback, and the auto-captions. Batches download
   as JSON files. Poll with `__watchStatus()`.
4. `media-watch import <files>` unpacks them into `<root>/videos/<id>/` (frames + `capture.json`).
5. `media-watch notes [--batch]` has Claude (Opus 5.5) watch each video: hook, first frame, format,
   pacing, payoff, swipe risk, and 1-10 scores. It never sees view counts.
6. `media-watch learn [--batch]` contrasts each training creator's hit with their flop, computes paired
   sign tests over measured and watched features, and writes `playbook.md`.
7. `media-watch judge --mode title|watch|watch_playbook [--batch]` shows held-out pairs (both orders,
   to cancel position bias) and asks which one broke out.
8. `media-watch eval` reports accuracy vs a coin flip with a bootstrap 95% interval, Brier score and log
   loss, plus a logistic model trained on the measured+watched features of training creators.

`--batch` uses the Message Batches API (half price, results in minutes to hours).
`ANTHROPIC_API_KEY` must be in the environment; never write it to a file.

## Caveats

- Capturing YouTube video in a browser for analysis is against YouTube's Terms of Service; the project
  owner accepted that risk for research. Only stills and measurements are stored, not video.
- View counts were fetched once (Dec 2026); a "flop" may still be growing. Pairs need 14+ days of age.
- Topic and luck explain much of virality; the held-out test is the only number to trust.
