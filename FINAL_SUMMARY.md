# MARK — Current Architecture Summary

## AI provider

Gemini is the only cloud AI provider. Typed chat, reasoning, planning, tool selection and calls, memory summaries, vision, and Gemini Live voice all use the configured Gemini models and `GEMINI_API_KEY` credential. Provider routing and model settings live in `config/llm.json` and `core/llm.py`.

The offline profile disables cloud inference while supported local commands remain available. Local speech and local tools are separate from the cloud model provider.

## Reliability and privacy

- Cloud calls use per-task request budgets, retries for transient Gemini failures, and a Gemini circuit breaker.
- Cloud content is subject to the configured redaction and privacy policy.
- Completed work is preserved and reported as partial if later steps fail.
- API credentials are stored using the OS credential manager or environment variables; do not commit secret files.

## Setup

Use the project interpreter and follow [SETUP.md](SETUP.md). Configure a Gemini API key in MARK or set `GEMINI_API_KEY`. Run `setup.py --doctor` for a dependency preflight and `setup.py --test-gemini` to check a configured key.
