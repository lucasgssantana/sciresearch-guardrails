---
name: peer-review-redteam
description: Adversarial Reviewer-2 simulation to identify methodological, statistical, logical, and transparency flaws before submission.
---

# Peer Review Red-Teaming Protocol

## Critical Audit Checklist
Classify every finding as either **Major Revision (Blocking)** or **Minor Revision**:

1. **Internal and Statistical Validity:** Check for *p*-hacking, unadjusted multiple comparisons (Bonferroni/FDR), *HARKing*, or overinterpretation of marginal *p*-values (.05 to .10).
2. **Sample Size and Power:** Verify sample size justification, selection bias, and unreported attrition or missingness mechanisms.
3. **Internal Consistency:** Confirm that Introduction objectives match Method tests and Results outputs, and that Discussion claims do not extrapolate beyond the data.
4. **Transparency and Reproducibility:** Audit code availability, random seeds, exclusion rules, and explicit reporting of limitations.

## Output Format
Report each item as: **[Severity] -> [Section/Location] -> [Technical Flaw] -> [Recommended Fix]**.
