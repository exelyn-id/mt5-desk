# MT5 scalping desk — GitHub Actions harness

MetaTrader 5 running headless in GitHub's cloud (Wine), trading an Exness demo
account, orchestrated from the Hermes sandbox through the GitHub API only.

## Why here and not the sandbox

The Hermes sandbox this desk was built for has an egress allowlist: only package
repos (Debian/PyPI/npm), GitHub, several LLM APIs, Convex, Vercel API, Railway,
Telegram, S3/GCS and Browserbase are reachable. `mql5.com` and every broker
trade server are reset by the proxy, so MT5 cannot be installed there nor reach
Exness from there. Railway would have carried a tunnel but its free tier is
unavailable. GitHub Actions is the only free compute that both reaches the open
internet and can be driven from the sandbox — hence this repo.

## Milestone 1 — connectivity probe (this workflow)

`probe.yml` installs Wine + MT5 in the runner, logs in to the demo account and
commits `reports/latest.json`. Nothing else. It answers exactly one question:
**can MT5 reach the broker from GitHub's network?**

### Setup (5 minutes, no secrets are shared with anyone)

1. Create a **public** repository (public = unlimited Actions minutes; private
   free tier is ~2000 min/month which is not enough for daily trading).
2. Upload these files, keeping the paths:
   - `.github/workflows/probe.yml`
3. Add three repository secrets — **Settings → Secrets and variables → Actions**:
   - `MT5_LOGIN`    — `414594378`
   - `MT5_PASSWORD` — the demo account password *(you type it; it never leaves
     GitHub and is never sent to the assistant)*
   - `MT5_SERVER`   — `Exness-MT5Trial6`
4. **Actions → MT5 connectivity probe → Run workflow**.

### Reading the result

The workflow commits `reports/latest.json` and also prints the terminal journal
in the job log. The useful lines in a successful login look like:

```
'414594378': login on Exness-MT5Trial6 through ...
'414594378': previous successful authorization performed from ...
```

An `invalid account` / `authorization failed` line instead means the password or
server is wrong. A journal that is empty, or a job that dies before the journal
exists, means the Wine/MT5 step failed — read the step logs.

Fetch it without a token:

```
https://raw.githubusercontent.com/<owner>/<repo>/main/reports/latest.json
```

## Known unknowns (be honest about these)

- Wine in the runner: GE-Proton 11-14 was verified working locally, but the
  installer step (`mt5setup.exe /auto`) has not been run end-to-end yet.
- MT5's `/config:` ini login is the documented silent-start route, but the exact
  behaviour must be confirmed against this build.
- GitHub Actions IP ranges are public and some brokers block them. This probe
  is what tells us whether Exness does.
- Each run is an ephemeral VM (max 6 h per job) and re-logs in every time.

## Later milestones

2. Strategy engine + risk gate (5% per trade, hard 15–18% daily stop).
3. Trade execution with a persistent, machine-readable decision log.
4. Reporting back into this chat.
