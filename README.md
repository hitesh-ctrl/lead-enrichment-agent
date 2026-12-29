# Lead Enrichment Agent

Give it company domains. It browses each site with a headless browser, reads the pages that matter, and returns
structured lead data: overview, target audience, contact emails, leadership with LinkedIn profiles, and a confidence
score.

A sample run on `postman.com`, `supabase.com` and `vapi.ai` is in [`output/output.json`](output/output.json).

## Setup

You need Python 3.11+ and two free API keys:

- [Groq](https://console.groq.com/keys): web search, and extraction when Gemini is unavailable
- [Gemini](https://aistudio.google.com/apikey): extraction. Optional, but recommended because Groq's free tier has a
  tight daily token limit


```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
cp .env.example .env               # then add your keys
```

## Run

```bash
python -m lead_agent postman.com supabase.com vapi.ai
```

Results are written to `output/output.json`, and a summary table is printed.

| Option | Effect |
|---|---|
| `-o leads.csv` | Write CSV instead of JSON (chosen by file extension) |
| `-f domains.txt` | Read domains from a file, one per line |
| `--max-pages 4` | Change the page budget per domain (default 7) |
| `--no-search` | Skip the web search step |

Models and limits can be changed in `.env`; see [`.env.example`](.env.example).

## How it works

```
domain -> homepage -> rank links -> read best pages -> clean -> LLM extraction -> ground facts
                                         ^                                            |
                                         +---- LLM picks more pages if facts missing -+
                                                                                      |
                                              web search for founders / LinkedIn <----+
```

1. **Browse** (`browser.py`, `discovery.py`). Playwright renders each page, so JavaScript content is included.
   Same-site links are ranked by keyword, taking one page per topic (about, contact, pricing, press and so on).
   `robots.txt` is respected.
2. **Clean** (`cleaner.py`). Scripts, styles, SVGs, navigation, footers and customer testimonials are removed.
   The rest becomes Markdown, text repeated across pages is sent once, and long pages are cut to the passages most
   likely to hold useful facts. Several megabytes of HTML become about 4,000 tokens or fewer.
3. **Extract** (`llm.py`, `models.py`). Pydantic models are sent as strict JSON Schemas, so the reply always has the
   right shape.
4. **Fill gaps** (`agent.py`). If people, LinkedIn profiles or emails are missing, the LLM chooses up to three more
   pages from the links found so far, and extraction runs again.
   If emails are still missing, contact, brand and privacy pages are checked without the LLM.
5. **Search** (`agent.py`). If founders or profiles are still missing, one web search runs through Groq's built-in
   search tool. No separate search API key is needed.

### Keeping the data honest

- A person is kept only if their name appears in the page or search text.
- A LinkedIn URL is kept only if it is on the page, or in a search result that matches the person's name.
- Emails come from visible text and `mailto:` links on the company's own domain, not from the LLM.
- The LLM must label each person as staff, customer, investor or unclear, and only staff are kept. Without this,
  the investors on Supabase's company page and the customer quoted on Vapi's homepage were reported as leadership.
- `source` and `linkedin_source` show whether each fact came from the website or from web search.

### When things go wrong

| Problem | What happens |
|---|---|
| 404, timeout, server error | Recorded in `pages`; timeouts and transient errors are retried once |
| Bot protection or access denied | Detected (also when served as HTTP 200), recorded as `blocked`, never bypassed |
| Homepage unreachable | Retries on `www.`, then the domain is marked `failed` and the batch continues |
| LLM rate limit or outage | Retries, then falls back to the next model in `LLM_MODELS` |
| Every LLM unavailable | The profile is still written, with emails and the reason in `errors` |
| Interrupted run | Finished domains are already saved |

### Confidence score

The average of two numbers: how many fields were filled in (facts from web search count for less), and the LLM's own
estimate of how well the pages support its answer.

### Cost tracking

`usage` holds calls, models, tokens and estimated USD cost per domain, from the prices in `config.py`. It covers tokens
only, and counts cached tokens at full price, so it can overstate the bill. Web search uses far more tokens than
extraction, so `--no-search` is the main way to cut cost.

## Tests

```bash
pytest
```

The tests need no API key. A local web server plays the target sites, including 404, 403 and slow pages, and a fake
client plays the LLM.

## Limitations

- Groq's free tier allows 200,000 tokens per model per day, and one web search can use tens of thousands. That is
  enough for a few runs a day. When the quota is gone the run still finishes, with the search error in `errors`.
- LinkedIn matches from web search rely on the person's name, so a very common name could match the wrong profile.
- Titles found through web search can be out of date.
