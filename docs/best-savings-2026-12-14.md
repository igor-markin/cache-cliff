# cache-cliff: best savings cases ("up to"), 2026-12-14

Method: offline replay of local Claude Code transcripts (~/.claude/projects/*/*.jsonl, 1,031 sessions), cache-cliff from main (default settings: steps_ahead 10, handoff 4,000, min_context_tokens), Anthropic list prices. No model calls, no money. The same replay as docs/evidence.md "Savings replay": at every prompt the plugin's measure()+costs() decide; if stay > fresh, a hint fires and the replay follows it (repeat mode), re-pricing the following real calls with the context cut to S + handoff. Scripts: scratchpad tools/best.py (+ replay_now.py). Everything below is an ESTIMATE except row 3 (measured costs of real calls).

| # | Up to | Figure | Case | How |
|---|---|---|---|---|
| 1a | **3.3x** (−70%) | next 10 steps $3.02 here vs $0.91 fresh; $2.11 saved by one hint (the largest $ of 209 hints) | 7c64b376…, Opus 5.5, 2026-10-12, 283,379 tokens, fresh start 81,072, after 137 min idle | plugin's own sums at the hint |
| 1b | **4.8x** (−79%) | $0.125 vs $0.026 | d41b8318…, Haiku 5.5, 2026-11-17, 133,916 tokens | highest stay/fresh ratio; Haiku's >100K prompt tier inflates it. 8 hints with fresh start S = 0 (unmeasured) excluded: they gave a meaningless 21x |
| 2a | **$33.57** saved in one session | $97.79 → $64.22 after the first hint (−34%) | 16c8fb98…, Opus 5.5, 2026-10-19 | after-first-hint spend vs replay |
| 2b | **−52%** in one session | $12.00 → $5.73 ($6.27) | 13ef0243…, Opus 5.5, 2026-11-08 | cutoff: sessions with ≥ $1 spend after the first hint (144 hinted sessions in all) |
| 3a | **98x** one step | $7.14 vs $0.073 the step before | 919aa733…, Fable 5.1, 2026-10-07, 340,996 tokens, 583 min idle, 1h cache | measured; steps after idle > TTL, previous step ≥ $0.01 (258 such steps) |
| 3b | **39x** | $1.35 vs $0.035 | 76c4a3c6…, Sonnet 5.5, 2026-12-08, 336,407 tokens, 456 min idle | measured |
| 3c | **13x** | $2.30 vs $0.17 (step 185) | 7c64b376…, Opus 5.5 | measured; current hero |

Per model, best % saved per session (≥ $1 after first hint):
- Opus 5.5: −52% (13ef0243…, $12.00 → $5.73), 56 sessions
- Sonnet 5.5: −44% (93287050…, $35.17 → $19.76), 32 sessions
- Haiku 5.5: −49% (d41b8318…, $2.10 → $1.07), 1 session only
- Fable 5.2: −14% (9e3dd36a…, $11.36 → $9.79), 3 sessions
- Fable 5.1: no hint fired.

Caveats: rows 1–2 are replays of a counterfactual (the fresh session's own work is assumed identical); row 3 is the cost of the cache re-write, not a saving by itself (cache-cliff can only warn before it). Totals for context: $199.64 saved over all sessions (3.8% of all spend, 23.1% of spend after hints).
