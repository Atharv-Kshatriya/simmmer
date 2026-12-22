# Free server without a card: Render + Supabase

- **Render** (free web service) runs the API, the review screen, the scoreboard and the scheduler in one process.
- **Supabase** (free Postgres) keeps all the data.

Neither company's pricing page says whether sign-up needs a card. If either one asks for a card, stop there.

## 1. Database (Supabase)

1. Sign up at [supabase.com](https://supabase.com) and create a project. Save the database password. Any region works, but note it for step 3.
2. **Turn the Data API off** (an option when creating the project, or later in the project's API settings). Simmmer does not use it. The tables are also locked with row-level security, so this is a second lock, not the only one.
3. Click **Connect** and copy the **Session pooler** connection string (port `5432`). The direct connection is IPv6-only, which Render cannot reach, and the transaction pooler (port `6543`) is not suitable.

## 2. Settings file (laptop, once)

```bash
bash deploy/render-env.sh
```

Open `.env.render` and replace `PASTE_SUPABASE_SESSION_POOLER_URL` with the string from step 1, with your database password in it. Keep `?sslmode=require` at the end. If the password contains symbols such as `@` or `#`, they must be URL-encoded; a password of letters and digits avoids this.

Keep a second copy of `SIMMMER_CONTACT_KEY` somewhere safe: without it, stored phone numbers cannot be read.

## 3. Web service (Render)

The code must be in a GitHub repository (private is fine).

1. Sign in at [render.com](https://render.com) with GitHub. **New → Web Service**, then pick the repository and branch.
2. Language **Docker**, instance type **Free**, and the Render region nearest the database: **Frankfurt** for a European Supabase region, **Singapore** for an Asian one. The host name in the connection string shows the region (`eu-west-1` is Ireland).
3. **Environment → Add from .env**: paste the contents of `.env.render`.
4. **Health check path:** `/healthz`. Then create the service.

Addresses: `https://<service>.onrender.com/` (public landing page), `/admin` (team), `/scoreboard` (public), `/v1/readings` (loggers).

## 4. Keep it awake

A free service sleeps after 15 minutes without visitors, and the scheduler sleeps with it. Create a free uptime monitor (for example [UptimeRobot](https://uptimerobot.com)) on `https://<service>.onrender.com/healthz`, every 5 minutes. It also emails you if the server goes down.

Render gives 750 free hours a month, enough for one service all month. Do not run a second free service in the same workspace.

If the server restarts anyway, it catches up on the jobs it missed, and loggers keep their readings and upload them again later.

## Running commands

The free plan has no shell, so run `simmmer` commands on the laptop against the hosted database:

```powershell
$env:VIRTUAL_ENV = "$HOME\.venvs\simmmer"; uv pip install -e ".[postgres]"     # once
$env:SIMMMER_ENV_FILE = ".env.render"
simmmer add-site ...
simmmer backup
```

Close that terminal afterwards, or run `Remove-Item Env:SIMMMER_ENV_FILE`, to go back to the local database.

**Run `simmmer backup` at least weekly.** Supabase's free plan keeps no backups. The copy goes to `out/backups/` and contains encrypted phone numbers, so treat it as private.

## Limits

- **Voice notes are off.** The recorded clips are personal data and stay out of git, and there is no disk to put them on. Text and chart still work.
- **LightGBM correction is off**, because trained models are not in git either. The site offset still works.
- **Database size:** 500 MB. Minute readings from 15 loggers take about 110 MB in 5 weeks.
- **Traffic:** Supabase's free plan allows 5 GB a month. `SIMMMER_QC_LOOKBACK_HOURS=6` is there to stay below it.
- **Slow processor:** the free service gets a tenth of a CPU, so the 16:30 job may take several minutes with 15 sites. An upload that times out meanwhile is retried by the logger.
