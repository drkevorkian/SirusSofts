# Exact arithmetic in Sirus

Send one line beginning with `calc:` followed by an expression:

```text
calc: (82 - 17) * 3 / 4
```

The queue returns `Exact result: 195/4`. Results with a non-integer value remain
exact fractions. No model or document lookup is called for an explicit
calculation. The command accepts basic arithmetic only; it does not convert
units, interpret a natural-language question, or run any code.
