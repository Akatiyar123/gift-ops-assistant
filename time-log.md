# Time log

**Planned:** 4 hours. **Actual:** about 3 hours. Times are approximate.

| Stage | What was done | Time |
| --- | --- | --- |
| 1. Setup | Checked the dataset, calculated the expected answers, set up the project and Docker files | 10 min |
| 2. Build | Data loader, SOP rules, SQLite storage, five tools, agent loop, API and first tests | 25 min |
| 3. Model testing | Ran the 10 sample queries on the real model, fixed wrong answers, added tests, recorded the transcript | 35 min |
| 4. Delivery | README, GitHub and a test from a clean clone | 30 min |
| 5. Device testing and other work | Ran the app on different devices | 1 hr 20 min |
| **Total** | | **about 3 hr** |

## Where the time went

Testing took longer than building. The tools gave correct results early, but the model sometimes described them wrongly. This led to three main changes:

- Answers are checked for team names and priorities as well as numbers.
- False claims, such as "the manager has been notified", are blocked.
- Work-order confirmations are written by code, not by the model.
