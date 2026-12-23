# 0003: Data validation: pandera

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Ingested data comes from an external API that can change shape, return nulls or duplicate
rows. Bad rows silently become bad features and a worse model. The pipeline must check types,
nulls, duplicates and value ranges (1.6) and fail loudly before training. The checks run in
the training flow and in tests, on pandas DataFrames.

## Options considered
1. **pandera**
   - Pros: schemas are Python classes next to the code that uses them; checks run on whole
     DataFrames (types, nullability, uniqueness, ranges, custom checks); errors list the
     failing rows; small dependency; supports pandas and polars.
   - Cons: fewer built-in reports for non-engineers; less suited to checks across many
     sources or a warehouse.
2. **Great Expectations**
   - Pros: large library of ready-made expectations; generated "data docs" reports; connects
     to many data sources.
   - Cons: more setup (project context, stores, configuration) than one pipeline needs;
     heavier dependency; checks live apart from the Python code.
3. **pydantic models per row**
   - Pros: already used for request validation in the FastAPI service (0007).
   - Cons: validates one record at a time, so slow on large DataFrames, and it can't express
     dataset-level rules such as "no duplicate run IDs".

## Decision
pandera. It checks DataFrames in plain Python with little setup, and the schemas can be
reused in tests and in the training flow.

## Consequences
- Easier: one schema per table, versioned with the code; a failing check stops the flow with
  the offending rows in the error.
- Harder: no generated HTML reports; anything beyond the DataFrame (for example comparing two
  snapshots) has to be written as custom checks.
- Revisit if: people outside engineering need data quality reports, or validation has to run
  against a warehouse. Great Expectations would fit better then.
