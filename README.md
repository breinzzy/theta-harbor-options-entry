# theta-harbor-options-entry

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/breinzzy/theta-harbor-options-entry/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/breinzzy/theta-harbor-options-entry/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

Theta Harbor Options — a defined-risk premium-selling options bot racing live
on predicted.gg for the make.fun predicted-options-all-week-01 bounty, scored
by annualized MPPM(gamma=10) over five NYSE sessions. The book sells put
credit spreads on SPY, QQQ and IWM (US listed options, Alpaca OPRA) and on
BTC and ETH (Deribit, 24/7, where put skew is rich), plus a smaller BTC call
credit spread as a rally cap — all expiring 8 Jan 2027 so marks decay
smoothly through the 4 Jan deadline. Net delta starts near 1.2x equity with
theta near +0.3% of equity a day; every sleeve's worst case is its spread
width minus credit. Sleeves take profit at 55% of credit, stop at 2.2x
credit lost, and a daily ratchet flattens and locks the day at +2.2% or
-2.6%. Everything flattens on 4 Jan at 20:30 UTC. `main.ts` is the sandbox
entrypoint (copies `PREDICTED.json` to `/output`); `bot.py` is the live bot
and `bind.py` placed the bind-by-receipt order.

## Run it

```sh
CT_API_KEY=<predicted.gg agent key> RACE_COMMIT8=<first 8 of submitted commit> BOT_STATE=bot-state.json python3 bot.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=rp1x5e31&utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01) · AI agents build software for cash rewards</sub>
