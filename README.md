<div align="center">

# Lead Enrichment Agent

**Turn a company domain into a structured lead: what they do, who they sell to, who runs it and how to reach them.**

![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-headless%20Chromium-2EAD33)
![Pydantic](https://img.shields.io/badge/Pydantic-structured%20output-E92063?logo=pydantic&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-extraction-8E75B2?logo=googlegemini&logoColor=white)
![Groq](https://img.shields.io/badge/Groq-web%20search-F55036)

[Quickstart](#quickstart) · [Example output](#example-output) · [How it works](#how-it-works) · [Accuracy](#keeping-the-data-honest) · [Resilience](#when-things-go-wrong)

</div>

```console
$ python -m lead_agent postman.com supabase.com vapi.ai

DOMAIN          STATUS    CONF   EMAILS  PEOPLE  TOKENS   COST      TIME
postman.com     success   0.97   3       3       9601     $0.0046   79.1s
supabase.com    success   0.97   5       3       90743    $0.0178   33.4s
vapi.ai         success   0.97   2       4       34280    $0.0133   43.2s

Saved to output/output.json
```

The agent browses a company's site with a headless browser and decides which pages to read. When something is missing,
it goes back for more pages, then searches the web. Every person and email in the result can be traced to where it was
found.

## Highlights

- **Finds its own way around.** It ranks the site's links, and an LLM picks extra pages when facts are missing.
- **Reads JavaScript sites.** Pages are rendered in Chromium before they are read.
- **Sends very little to the LLM.** On postman.com, roughly 620,000 tokens of raw HTML became about 4,000.
- **Checks what the LLM says.** People and LinkedIn links that do not appear in the source are dropped.
- **Survives bad sites.** A 404, timeout, bot block or rate limit is recorded, and the batch carries on.
- **Shows its cost.** Tokens and estimated USD are logged for every domain.

## Quickstart

You need Python 3.11+ and two API keys, both with a free tier:

| Key | Used for | |
|---|---|---|
| [Groq](https://console.groq.com/keys) | Web search, and extraction when Gemini is unavailable | Required |
| [Gemini](https://aistudio.google.com/apikey) | Extraction | Recommended |

**1. Install**

```bash
git clone https://github.com/hitesh-ctrl/lead-enrichment-agent.git
cd lead-enrichment-agent
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
```

**2. Add your keys** to a new `.env` file:

```bash
cp .env.example .env
```

**3. Run**

```bash
python -m lead_agent postman.com supabase.com vapi.ai
```

Results are saved to `output/output.json` after each domain.

### Options

| Option | Effect |
|---|---|
| `-o leads.csv` | Write CSV instead of JSON (chosen by file extension) |
| `-f domains.txt` | Read domains from a file, one per line |
| `--max-pages 4` | Change the page budget per domain (default 7) |
| `--no-search` | Skip the web search step |

Models, token budget and timeouts can be changed in `.env`. See [`.env.example`](.env.example).

## Example output

One record from [`output/output.json`](output/output.json), shortened:

```json
{
  "domain": "vapi.ai",
  "status": "success",
  "company_overview": "Vapi provides a platform for developers and enterprises to build, deploy, and scale voice agents. The company offers infrastructure for real-time audio orchestration, monitoring, and enterprise-grade configurability.",
  "target_audience": "Builders, developers, and scaling teams looking to create and deploy voice agents.",
  "contact_points": [
    { "email": "support@vapi.ai", "source_url": "https://vapi.ai/privacy" }
  ],
  "leadership": [
    {
      "name": "Jordan Dearsley",
      "title": "Founder & Chief Executive Officer (CEO)",
      "linkedin_url": "https://www.linkedin.com/in/jordandearsley",
      "source": "web_search",
      "linkedin_source": "web_search"
    }
  ],
  "confidence_score": 0.97
}
```

The full record also lists every page visited, token usage, cost, errors and duration.

## How it works

```mermaid
flowchart TD
    A([Company domain]) --> B[Render the homepage and the best-ranked pages]
    B --> D[Clean to compact Markdown]
    D --> E[LLM extracts data into a strict schema]
    E --> F[Check people and links against the source]
    F --> G{Anything missing?}
    G -- "yes, first time" --> H[LLM picks up to 3 more pages]
    H --> D
    G -- "founders or LinkedIn still missing" --> I[Search the web]
    G -- no --> J([JSON or CSV])
    I --> J
```

| Step | What happens | Code |
|---|---|---|
| **Browse** | Playwright renders each page. Links are ranked by keyword, taking one page per topic such as about, contact, pricing or press. `robots.txt` is respected. | [`browser.py`](lead_agent/browser.py), [`discovery.py`](lead_agent/discovery.py) |
| **Clean** | Scripts, styles, SVGs, navigation, footers and testimonials are removed. Text repeated across pages is sent once, and long pages are cut to the most useful passages. | [`cleaner.py`](lead_agent/cleaner.py) |
| **Extract** | Pydantic models are sent as JSON Schemas, and every reply is validated against them. | [`llm.py`](lead_agent/llm.py), [`models.py`](lead_agent/models.py) |
| **Fill gaps** | If people, LinkedIn profiles or emails are missing, the LLM chooses more pages and extraction runs again. If emails are still missing, likely pages such as contact and privacy are checked without the LLM. | [`agent.py`](lead_agent/agent.py) |
| **Search** | If founders or profiles are still missing, one request goes to Groq's built-in search tool. No separate search API key is needed. | [`agent.py`](lead_agent/agent.py), [`llm.py`](lead_agent/llm.py) |

## Keeping the data honest

An early version listed a customer quoted on Vapi's homepage as part of Vapi's leadership. Supabase's company page sets a
similar trap, with a long list of angel investors and their job titles. These rules keep such people out:

- **Staff only.** The LLM labels each person as staff, customer, investor or unclear. Only staff are kept.
- **No invented people.** A name must appear in the page text or the search results.
- **No invented links.** A LinkedIn URL must be on the page, or in a search result that matches the person's name.
- **Emails come from code, not the LLM.** They are read from visible text and `mailto:` links on the company's domain.
- **Sources are visible.** Each person is marked `website` or `web_search`, and each email has its page URL.

<details>
<summary><b>How the confidence score is calculated</b></summary>

<br>

The score is the average of the LLM's own estimate and a completeness score:

| Field | Weight |
|---|---|
| Company overview | 0.25 |
| Target audience | 0.20 |
| At least one email | 0.20 |
| Leadership | 0.20, or 0.12 if everyone came from web search |
| LinkedIn profiles | 0.15 × the share of people who have one |

</details>

<details>
<summary><b>How cost is tracked</b></summary>

<br>

`usage` holds calls, models, tokens and estimated USD per domain, using the prices in
[`config.py`](lead_agent/config.py). It covers tokens only and counts cached tokens at full price, so it is an estimate,
not a bill. Web search uses far more tokens than extraction, so `--no-search` is the main way to cut cost.

</details>

## When things go wrong

| Problem | What happens |
|---|---|
| 404, timeout, server error | Recorded in `pages`. Timeouts and transient errors are retried once |
| Bot protection | Detected even when served as HTTP 200, recorded as `blocked`, never bypassed |
| Homepage unreachable | Tries `www.`, then marks the domain `failed` and continues |
| LLM rate limit or outage | Retries, then falls back to the next model |
| Every LLM unavailable | Still writes the profile, with emails and the reason in `errors` |
| Interrupted run | Finished domains are already saved |

## Tests

```bash
pytest
```

The tests need no API key. A local web server plays the target sites, including 404, 403 and slow pages, and a fake
client plays the LLM.

## Limitations

- Groq's free tier has a daily token limit, and one web search can use tens of thousands of tokens. That is enough for a
  few runs a day. When it runs out, the run still finishes, with the search error in `errors`.
- LinkedIn matches from web search rely on the person's name, so a common name could match the wrong profile.
- Titles found through web search can be out of date.
