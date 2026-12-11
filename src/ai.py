"""AI explanation layer.

Same fallback shape as the meeting-notes project: try each Gemini model in
order, then fall back to Groq. The explanation is optional: the Buy/Sell/Hold
signal always comes from the rule engine in signals.py, never from the model.

news.py also uses ask_ai() to label headlines, with temperature 0 so the
labels stay consistent.
"""

import os

import requests

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
]

GROQ_MODELS = [
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]

AI_TIMEOUT_S = 20


def _key_set(value):
    return bool(value and not value.startswith("your_"))


def ai_available():
    return _key_set(GEMINI_API_KEY) or _key_set(GROQ_API_KEY)


def ask_ai(prompt, temperature=0.7):
    """Return (text, model_name). Raises if every model fails."""
    last_error = None

    if _key_set(GEMINI_API_KEY):
        for model in GEMINI_MODELS:
            # The key goes in a header, not the URL, so it never appears in error messages or logs.
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": temperature},
            }
            try:
                response = requests.post(
                    url,
                    json=payload,
                    headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
                    timeout=AI_TIMEOUT_S,
                )
                data = response.json()
                if "candidates" in data:
                    parts = ((data["candidates"][0].get("content") or {}).get("parts")) or []
                    text = "".join(p.get("text", "") for p in parts).strip()
                    if text:
                        print(f"[AI] Responded with: {model}")
                        return text, model
                    last_error = "empty response"
                else:
                    last_error = (data.get("error") or {}).get("message", "Unknown error")
                print(f"[AI] {model} failed: {last_error}")
            except requests.RequestException as e:
                last_error = type(e).__name__
                print(f"[AI] {model} network error: {last_error}")
            except Exception as e:  # noqa: BLE001
                last_error = str(e)
                print(f"[AI] {model} exception: {e}")
    else:
        last_error = "GEMINI_API_KEY is not set"

    if _key_set(GROQ_API_KEY):
        print("[AI] Trying Groq fallback...")
        try:
            from groq import Groq

            client = Groq(api_key=GROQ_API_KEY, timeout=AI_TIMEOUT_S, max_retries=1)
            for groq_model in GROQ_MODELS:
                try:
                    completion = client.chat.completions.create(
                        model=groq_model,
                        messages=[{"role": "user", "content": prompt}],
                        temperature=temperature,
                        max_tokens=1024,
                    )
                    text = (completion.choices[0].message.content or "").strip()
                    if text:
                        print(f"[AI] Responded with: Groq {groq_model}")
                        return text, f"Groq {groq_model}"
                    last_error = "empty response"
                    print(f"[AI] Groq {groq_model} failed: empty response")
                except Exception as e:  # noqa: BLE001
                    last_error = str(e)
                    print(f"[AI] Groq {groq_model} failed: {e}")
        except Exception as e:  # noqa: BLE001
            last_error = str(e)
            print(f"[AI] Groq client error: {e}")

    raise RuntimeError(f"All models failed. Last error: {last_error}")


def build_prompt(symbol, name, currency, analysis, risk):
    reasons = "\n".join(f"- {s['text']} (weight {s['weight']})" for s in analysis["signals"])
    latest = analysis["latest"]
    agreement = analysis["agreement"]

    def r(key):
        return "Not available" if not risk or risk.get(key) is None else round(risk[key], 4)

    def val(v, digits=2):
        return "Not available" if v is None else round(v, digits)

    return f"""
You are a technical analyst writing for a beginner investor.

CRITICAL INSTRUCTIONS:
- Use ONLY the readings listed below. Do NOT invent, assume or hallucinate any
  number, news item, price target, company event or fundamental.
- If something is not listed below, do not mention it.
- The news reading is only a count of headline labels. Do not guess what the
  news stories were about.
- Do NOT give investment advice and do NOT tell the reader to buy or sell.
- Do NOT contradict the signal below. Your job is to explain how the rules
  arrived at it, not to form your own opinion.

FORMATTING INSTRUCTIONS:
- Plain prose, 3 to 5 short sentences, no headings, no bullet points, no Markdown.
- Mention the two or three readings that mattered most, and one that disagrees
  if there is one.
- End with one sentence on what would change the signal.

Readings:

Stock: {name} ({symbol}), prices quoted in {currency}
Signal from the rule engine: {analysis['recommendation']}
Weighted score: {analysis['score']} out of a possible range -{analysis['maxScore']} to +{analysis['maxScore']}
Signal agreement: {agreement['agreeing']} of {agreement['active']} active signals agree
Latest close: {val(latest['close'])}
SMA 20: {val(latest['sma20'])}
SMA 50: {val(latest['sma50'])}
EMA 20: {val(latest['ema20'])}
RSI 14: {val(latest['rsi14'], 1)}
MACD histogram: {val(latest['macdHistogram'], 4)}
Annualized volatility: {r('annualizedVolatility')}
Max drawdown: {r('maxDrawdown')}
Sharpe ratio: {r('sharpeRatio')}

Rule-by-rule reasons:
{reasons}

Write the explanation now.
""".strip()


def explain_signal(symbol, name, currency, analysis, risk):
    """Return {'text': ..., 'model': ...} or None if no AI key is configured."""
    if not ai_available():
        return None
    text, model = ask_ai(build_prompt(symbol, name, currency, analysis, risk))
    return {"text": text, "model": model}