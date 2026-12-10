# Jewellery Shop Agent

A chat-based AI agent for a jewellery shop. Staff talk to it in plain language. It records customers and orders, tracks deposits and balances, and assigns work to goldsmiths. The data lives in a local SQLite file.

## Setup

1. Install Python 3.10+ and the Anthropic SDK:
   ```
   pip install anthropic
   ```
2. Set your API key (PowerShell):
   ```
   $env:ANTHROPIC_API_KEY = "your_key_here"
   ```
3. Optional: choose the model or database file:
   ```
   $env:ANTHROPIC_MODEL = "claude-haiku-5-5"
   $env:JEWELLERY_DB = "C:\shop\jewellery.db"
   ```
4. Run:
   ```
   python jewellery_agent.py
   ```

## Example session

```
staff> Add a customer Priya Shah, phone 0300-1234567
staff> She wants a 22k gold necklace, 18 g, price 185000, due 2027-01-20, deposit 100000 today
staff> Assign order 1 to goldsmith 2 for casting, due 2027-01-08
staff> Which orders are overdue?
staff> Mark job 1 as done
```

## What it does

- **Customers:** create records, search by name or phone, and avoid duplicates.
- **Orders:** store item, metal, karat, weight, stones, size, price, due date, and notes. Track payments and the balance.
- **Workflow:** orders move through received → design → awaiting_deposit → in_production → quality_check → ready → delivered (or cancelled).
- **Business rules enforced in code, not just in the prompt:**
  - Production needs at least 50% deposit.
  - Delivery needs full payment.
  - Payments cannot exceed the order price.
  - Work cannot be assigned to delivered or cancelled orders.
  - Only active goldsmiths can receive jobs.
- **Goldsmith jobs:** assign casting, setting, polishing, or engraving with a due date and instructions. Track status: assigned → in_progress → done (or returned for rework). The agent suggests quality check when all jobs are done.
- **Audit log:** every change is written to the `events` table.
- **Overdue tracking:** list orders past their due date that are not delivered or cancelled.

## Files

- `jewellery_agent.py` — the whole agent: database schema, tools, rules, and chat loop.

## Changing the business rules

- Deposit percentage: `MIN_DEPOSIT_RATIO` near the top of the file.
- Order and job stages: `ORDER_STATUSES` and `JOB_STATUSES`.
- Currency, tax, and receipts are not included yet. Add them as new tools if needed.

## Suggested next steps

- Add a daily report tool (today's due jobs, overdue orders, cash received).
- Add a simple web or WhatsApp front end so customers can check their order status. Only expose read-only order status to customers.
- Add backups: copy `jewellery.db` regularly.
- Add a review step before large price changes or deletions.

## Notes

- This is a starting point. It has not been run in this chat, so test it with dummy data first.
- Keep the API key out of the code and out of shared files.
