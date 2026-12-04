# Strøm – electricity price alerts (Odense, DK1)

- **Page:** https://vibes-480.github.io/electricity-/ (add to home screen)
- **Daily at 14:00:** ntfy write-up of tomorrow's hours (cheap / normal / expensive), best start times, and scheduled warnings.
- **Warnings:** 2 h before hours above `warn_expensive_kr` (high priority) or `warn_extreme_kr` (max priority). Quiet hours 23–07 except extreme.
- **Very cheap:** 1 h before hours at or below `cheap_alert_kr`, or when the spot price is negative.

Price = (spot + Vores Elnet Nettarif C + Energinet tariffs + elafgift + supplier markup) × 1.25 VAT.
Data: [Energi Data Service](https://www.energidataservice.dk/) (DayAheadPrices, DatahubPricelist), no key.

Settings are in `config.json`. Secrets: `NTFY_TOPIC` (required), `NTFY_URL` / `NTFY_TOKEN` (optional, for a self-hosted ntfy).

Manual runs: Actions → Daily prices → Run workflow → mode `test`, `dry-run`, `force` or `stats`.
