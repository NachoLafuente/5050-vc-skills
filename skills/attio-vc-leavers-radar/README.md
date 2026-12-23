# attio-vc-leavers-radar

**Every morning: the 5 best people who just left the companies you watch, with proof, written into your Attio.**

Pick 10 to 25 talent-dense companies (Stripe, OpenAI, Ramp...). Claude searches public posts for people who left them in the last 30 days, keeps only dated departures, ranks founders and stealth first, and hands you the top 5 with ex role, proof link and a LinkedIn. Say yes and they land in Attio with a note.

Free, MIT, by [5050Growth](https://5050growth.com). No code to run, no keys to paste: Claude uses the tools you already have connected.

---

## Install (2 minutes)

### Claude Code

Paste into a Claude Code session:

```
/plugin marketplace add NachoLafuente/5050-vc-skills
/plugin install 5050-vc-skills@5050-vc-skills
```

Then type `/attio-vc-leavers-radar`.

### Claude desktop or claude.ai

1. Download `attio-vc-leavers-radar.zip` from the [latest release](https://github.com/NachoLafuente/5050-vc-skills/releases/latest).
2. Open https://claude.ai/customize/skills (Customize > Skills), add a skill by uploading the zip, and turn it on.
3. New chat: "run the leavers radar".

In claude.ai there is no folder to save to, so it asks the setup questions each chat. Paste your company list to skip them.

---

## What you need connected

| For | Use | Without it |
|-----|-----|-----------|
| Search | Exa or Parallel (best), Firecrawl, or Claude's built-in web search | Stops and tells you |
| Writing to your CRM | The official Attio connector | You get the report only |
| LinkedIn list (optional) | HeyReach CLI | Skipped |
| Emails (optional) | Prospeo, Apollo or Hunter, your own key | LinkedIn and X only |

Built-in web search works, but in testing Exa and Parallel found far more dated posts.

---

## First run

It asks four questions once:

1. Which companies to watch (a preset list or your own 10 to 25)
2. Emails yes or no, and which finder
3. LinkedIn outreach list yes or no
4. Write to Attio, or report only

Then it searches, and shows something like:

```
1. Name, ex Head of Billing at Stripe (left 2026-11-24, DATED: "last day" post)
   Signal: stealth, building in revenue ops
   Reach: LinkedIn url
   Why ranked: seniority 5/5, founder signal, 8 days ago, 2 sources
   Proof: url
Also noticed (departure date unknown): ...
Filtered out: 4 joined another employer, 6 announcement-only
```

Nothing is written until you say yes.

---

## The one rule that makes it useful

**Announced is not left.** A "now building X" post today can come from someone who left nine months ago. Only people with a dated departure inside the last 30 days (a "last day" post, an end date on the role) make the top 5. Everyone else is listed under "Also noticed" with what would confirm it. Full rules in [SKILL.md](SKILL.md).

## Run it every morning

In Claude Code: `/schedule`, weekdays 07:00, prompt "Run the attio-vc-leavers-radar skill with my saved setup, show me the top 5, write nothing until I reply yes." A scripted version for cron or GitHub Actions, without Claude, is in [advanced/](advanced/README.md).

## What to expect

A handful of real names a week across 25 companies, not a firehose. On the first daily run across 10 companies, 3 people passed the dated-departure bar. Someone who leaves quietly and posts nothing will not show up.

## What it never does

- Never logs into LinkedIn or X, never scrapes them. Public search only.
- Never sends a message, connection request or campaign.
- Never writes to Attio or HeyReach without asking, and checks which Attio workspace it is connected to first.
- Never guesses an email or uses an old work address.

You are collecting data on named people: read the [data protection section](SKILL.md#data-protection-read-before-contacting-anyone) before contacting anyone.

---

Want it running unattended every morning into your fund's Attio, tuned to your watchlist? [Book 30 minutes](https://calendar.notion.so/meet/nacholafuentemoreno/gtm-expert).
