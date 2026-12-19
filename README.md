# Job watcher

Checks the careers pages of the companies in `config.yaml` twice a day and sends
**new** matching roles to your Telegram. It runs free on GitHub, even when your laptop is off.

## One-time setup (about 15 minutes)

### 1. Make a Telegram bot
1. In Telegram, open **@BotFather**, send `/newbot`, and follow the steps.
2. Copy the **token** it gives you (looks like `123456:ABC-xyz...`).
3. Open your new bot and send it any message, like `hi`.
4. In a browser, open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
   and find `"chat":{"id":` followed by a number. That number is your **chat ID**.

### 2. Put the code on GitHub
1. Sign in to GitHub and create a **new private repository** (e.g. `jobwatch`).
2. Click **Add file → Upload files** and upload everything from this folder,
   including the `.github` folder. (If the upload hides `.github`, create the file
   `.github/workflows/watch.yml` with **Add file → Create new file** and paste its contents.)

### 3. Add your Telegram details as secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**:
- `TELEGRAM_BOT_TOKEN` = your bot token
- `TELEGRAM_CHAT_ID` = your chat ID

### 4. Allow it to save its memory
Repo → **Settings → Actions → General → Workflow permissions** → choose
**Read and write permissions** → Save.

### 5. Run it once
Repo → **Actions → Job watcher → Run workflow**.
You'll get a Telegram message listing the roles that match right now, plus a
**source check** showing ✅ / ❌ for each company.

After that it runs on its own at about 8:47 am and 5:47 pm India time. You get:
- a message whenever new matching roles appear, grouped by company with links;
- at least one short update every day, even when nothing is new, so you know it's running;
- a ⚠️ warning if a company's page stops working.

## Changing what it watches
Edit `config.yaml` on GitHub (pencil icon):
- **keywords → include / exclude** controls which titles count.
- **For you / Worth a shot**: the watcher reads each new role's description. Roles asking for no experience (or up to 6 months) go to "🎯 For you"; startup roles asking for under 2 years go to "🤞 Worth a shot"; mark big companies with `big: true` in config.yaml.
  Each role shows the experience asked for, a short "↳ looking for" line from its
  requirements, and skill tags.
- **message:** on a company sends its roles in a separate Telegram message
  (used for Goldman Sachs).
- **companies** is the list of sites. Remove any that show ❌ for several runs, or fix their URL.
  Companies on Greenhouse, Lever, Ashby or SmartRecruiters only need their board name
  (see the notes at the top of the companies list).

## Good to know
- Company websites change. If one stops working, you'll get a ⚠️ message after 3 failed runs.
- It only reads public job pages, at most twice a day.
- Free: a private repo gets 2,000 GitHub Actions minutes a month; this uses roughly 150–200.
