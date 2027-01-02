# Vision model failover

Tweetcord keeps its existing `AI_BASE_URL` / `AI_MODEL` request as the primary route. If an image request fails, it retries the **same image-bearing message payload** against each configured fallback in health-ranked order. It no longer silently converts a failed vision retry into a text-only request.

Configure any number of OpenAI-compatible vision endpoints through `AI_VISION_FALLBACKS`, a JSON array in the bot environment:

```json
[
  {"name":"groq-qwen","base_url":"https://api.groq.com/openai/v1","api_key_env":"GROQ_API_KEY","model":"YOUR_GROQ_MODEL_ID"},
  {"name":"openrouter-gemma","base_url":"https://openrouter.ai/api/v1","api_key_env":"OPENROUTER_API_KEY","model":"YOUR_OPENROUTER_MODEL_ID"}
]
```

Model IDs must be the exact API IDs supplied by each provider. Add or remove entries to change the candidate pool; no application-code changes are needed. Credentials stay in environment variables, never in the JSON or source control.

Fallbacks are ranked in memory using request failures, successes, and an exponential moving average of observed request latency. Repeated failures trigger exponential cooldowns, and successful models recover their ranking. This ranking reflects request availability and speed, not answer quality. The app cannot reliably infer vision capability from generic `/models` catalogues, so the candidate list is explicitly configured. Non-OpenAI-compatible providers need an adapter.

The primary gateway's internal routing remains opaque unless it returns routing metadata. This feature ranks configured fallback endpoints; it cannot inspect hidden gateway retries.