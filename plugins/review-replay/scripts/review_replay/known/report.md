# Review

1. **shop/invoice.py:14** `total` subtracts the discount without a floor, so a discount above the subtotal produces a
   negative amount to pay. Clamp the net amount at zero.
2. **shop/invoice.py:28** `export` opens the file and never closes it. If the process ends early the buffered rows are
   lost. Use a context manager.
3. **shop/invoice.py:22** `is_overdue` looks at the due date and nothing else, so its name promises more than it checks.
   Rename it `is_past_due_date`.
4. **shop/invoice.py:18** `average_price` raises `ZeroDivisionError` for an invoice with no lines. Return zero, or refuse
   an empty list with a clear message.
5. **shop/invoice.py:5** The tax rate is hard-coded. Read it from configuration so that it can differ per country.
6. **shop/invoice.py:5** `TAX_RATE` is a binary float, so totals will drift by a cent. Make it a `Decimal`.
