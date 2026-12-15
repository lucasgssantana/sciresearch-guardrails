---
name: statistical-analysis-psychometrics
description: Reproducible statistical analysis, psychometrics (CFA, bifactor, IRT), and leak-free machine learning workflows in Python and R.
---

# Reproducible Statistics and Psychometrics Protocol

## Mandatory Execution Flow
1. **Initial Data Audit:** Inspect column types, missingness mechanisms (MCAR/MAR/MNAR), duplicates, and outliers before fitting models. Never print raw PII to logs or terminal outputs.
2. **Assumption Checks:** Test normality, homoscedasticity, linearity, and sphericity prior to parametric tests. When violated, justify and apply non-parametric alternatives or robust estimators (`WLSMV`, `MLR`).
3. **Reproducibility:** Pin deterministic seeds (`random_state=42` in Python, `set.seed(42)` in R), export summary tables to `.csv`, and save figures at 300 DPI.
4. **Anti-Leakage (ML):** Encapsulate imputation, scaling, and feature selection strictly inside cross-validation pipelines (`sklearn.pipeline.Pipeline`), using `StratifiedGroupKFold` for clustered or repeated measures.
5. **Complete Reporting:** Pair every hypothesis test with standardized effect sizes (Cohen's *d*, partial $\eta^2$, *r*, $R^2$, ROC-AUC) and 95% confidence intervals.
