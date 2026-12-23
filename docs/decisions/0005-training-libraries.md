# 0005: Training libraries: scikit-learn and XGBoost

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
The model predicts a yes/no outcome (will this run fail) from tabular features: counts,
rates, categories and times known when the run starts (2.1). Failures are the minority class,
so the libraries need class weighting and probability outputs for threshold selection (2.4).
The roadmap needs a simple interpretable model, a stronger model, and per-prediction
explanations for the GitHub App (5.3).

## Options considered
1. **scikit-learn and XGBoost**
   - Pros: scikit-learn covers logistic regression, preprocessing pipelines, metrics
     (PR-AUC) and calibration; XGBoost is a gradient-boosted tree library that does well on
     tabular data, handles missing values natively, supports class weighting
     (`scale_pos_weight`) and has a scikit-learn compatible API; both have MLflow model
     flavors; tree explanations (SHAP) support XGBoost directly.
   - Cons: two libraries to keep compatible.
2. **scikit-learn and LightGBM**
   - Pros: similar accuracy to XGBoost on tabular data, often faster to train on large
     datasets; also has an MLflow flavor.
   - Cons: for a dataset this size, training speed does not matter, and accuracy is usually
     close to XGBoost; it stays the first thing to try if training time grows.
3. **PyTorch**
   - Pros: any architecture, needed for text or images.
   - Cons: on small tabular data, neural networks usually do no better than boosted trees and
     need more code, tuning and compute; explanations are harder.

## Decision
scikit-learn for the baseline model, pipelines and metrics; XGBoost for the main model. Boosted
trees are the standard strong choice for tabular data, and logistic regression gives an
interpretable reference to compare against.

## Consequences
- Easier: one scikit-learn style API across both models; logging and loading through MLflow
  flavors; SHAP explanations for the app.
- Harder: XGBoost has its own sources of randomness (row and column subsampling), so seeds
  must be set and logged on every run.
- Revisit if: training time becomes a bottleneck (try LightGBM), or features from text such
  as commit messages turn out to matter (consider a text model, still limited to information
  available when the run starts).
