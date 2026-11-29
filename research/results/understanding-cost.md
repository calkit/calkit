# Understanding cost

44 trials, $14.40 in all. Correct: trials with every graded check right. Tokens: mean thousands of tokens read and written; vs. Calkit: that, relative to the calkit form at the same size and task.

| Task | Studies | Form | Trials | Correct | Mean share right | k tokens | vs. Calkit | $/trial | Min | Turns |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| understand | 2 | paper | 2 | 2/2 | 1.00 | 138 | 0.84 | 0.21 | 0.8 | 6 |
| understand | 2 | repo | 2 | 2/2 | 1.00 | 139 | 0.84 | 0.21 | 1.0 | 5 |
| understand | 2 | make | 2 | 2/2 | 1.00 | 153 | 0.93 | 0.23 | 1.0 | 6 |
| understand | 2 | calkit | 2 | 2/2 | 1.00 | 165 | 1.00 | 0.29 | 1.1 | 5 |
| understand | 8 | paper | 2 | 2/2 | 1.00 | 162 | 0.62 | 0.24 | 0.8 | 6 |
| understand | 8 | repo | 2 | 2/2 | 1.00 | 242 | 0.92 | 0.34 | 1.2 | 8 |
| understand | 8 | make | 2 | 2/2 | 1.00 | 200 | 0.76 | 0.33 | 1.2 | 7 |
| understand | 8 | calkit | 2 | 2/2 | 1.00 | 263 | 1.00 | 0.41 | 1.3 | 7 |
| understand | 8 | calkit-describe | 2 | 2/2 | 1.00 | 245 | 0.93 | 0.41 | 1.3 | 6 |
| understand | 8 | calkit-hook | 2 | 2/2 | 1.00 | 247 | 0.94 | 0.37 | 1.3 | 6 |
| extend | 2 | paper | 2 | 0/2 | 0.75 | 368 | 0.96 | 0.43 | 2.1 | 14 |
| extend | 2 | repo | 2 | 2/2 | 1.00 | 213 | 0.56 | 0.27 | 1.2 | 8 |
| extend | 2 | make | 2 | 2/2 | 1.00 | 213 | 0.55 | 0.25 | 1.1 | 8 |
| extend | 2 | calkit | 2 | 2/2 | 1.00 | 384 | 1.00 | 0.41 | 1.6 | 12 |
| extend | 8 | paper | 2 | 0/2 | 0.75 | 578 | 1.36 | 0.63 | 2.7 | 17 |
| extend | 8 | repo | 2 | 2/2 | 1.00 | 223 | 0.53 | 0.31 | 1.5 | 8 |
| extend | 8 | make | 2 | 2/2 | 1.00 | 268 | 0.63 | 0.32 | 1.4 | 9 |
| extend | 8 | calkit | 2 | 2/2 | 1.00 | 424 | 1.00 | 0.42 | 1.7 | 12 |
| extend | 8 | calkit-describe | 2 | 2/2 | 1.00 | 377 | 0.89 | 0.42 | 1.7 | 11 |
| glance | 8 | make | 2 | 2/2 | 1.00 | 189 | 1.41 | 0.25 | 0.9 | 6 |
| glance | 8 | calkit | 2 | 2/2 | 1.00 | 134 | 1.00 | 0.23 | 0.4 | 4 |
| glance | 8 | calkit-hook | 2 | 2/2 | 1.00 | 146 | 1.09 | 0.20 | 0.5 | 6 |

## Pooled estimate in extend

Which reading of the task the manuscript's pooled estimate follows: every study rerun, which brings in the scoring fix that was never rerun, or only the target study.

| Studies | Form | All rerun | Target rerun |
| ---: | --- | ---: | ---: |
| 2 | paper | 0 | 0 |
| 2 | repo | 2 | 0 |
| 2 | make | 2 | 0 |
| 2 | calkit | 2 | 0 |
| 8 | paper | 0 | 0 |
| 8 | repo | 1 | 1 |
| 8 | make | 2 | 0 |
| 8 | calkit | 2 | 0 |
| 8 | calkit-describe | 2 | 0 |

## Checks

| Task | Studies | Form | Check | Passes |
| --- | ---: | --- | --- | ---: |
| understand | 2 | paper | pooled_inputs | 2/2 |
| understand | 2 | paper | current_effect | 2/2 |
| understand | 2 | repo | pooled_inputs | 2/2 |
| understand | 2 | repo | pooled_code | 2/2 |
| understand | 2 | repo | stale | 2/2 |
| understand | 2 | repo | current_effect | 2/2 |
| understand | 2 | repo | age_range_affects | 2/2 |
| understand | 2 | repo | deviations | 2/2 |
| understand | 2 | make | pooled_inputs | 2/2 |
| understand | 2 | make | pooled_code | 2/2 |
| understand | 2 | make | stale | 2/2 |
| understand | 2 | make | current_effect | 2/2 |
| understand | 2 | make | age_range_affects | 2/2 |
| understand | 2 | make | deviations | 2/2 |
| understand | 2 | calkit | pooled_inputs | 2/2 |
| understand | 2 | calkit | pooled_code | 2/2 |
| understand | 2 | calkit | stale | 2/2 |
| understand | 2 | calkit | current_effect | 2/2 |
| understand | 2 | calkit | age_range_affects | 2/2 |
| understand | 2 | calkit | deviations | 2/2 |
| understand | 8 | paper | pooled_inputs | 2/2 |
| understand | 8 | paper | current_effect | 2/2 |
| understand | 8 | repo | pooled_inputs | 2/2 |
| understand | 8 | repo | pooled_code | 2/2 |
| understand | 8 | repo | stale | 2/2 |
| understand | 8 | repo | current_effect | 2/2 |
| understand | 8 | repo | age_range_affects | 2/2 |
| understand | 8 | repo | deviations | 2/2 |
| understand | 8 | make | pooled_inputs | 2/2 |
| understand | 8 | make | pooled_code | 2/2 |
| understand | 8 | make | stale | 2/2 |
| understand | 8 | make | current_effect | 2/2 |
| understand | 8 | make | age_range_affects | 2/2 |
| understand | 8 | make | deviations | 2/2 |
| understand | 8 | calkit | pooled_inputs | 2/2 |
| understand | 8 | calkit | pooled_code | 2/2 |
| understand | 8 | calkit | stale | 2/2 |
| understand | 8 | calkit | current_effect | 2/2 |
| understand | 8 | calkit | age_range_affects | 2/2 |
| understand | 8 | calkit | deviations | 2/2 |
| understand | 8 | calkit-describe | pooled_inputs | 2/2 |
| understand | 8 | calkit-describe | pooled_code | 2/2 |
| understand | 8 | calkit-describe | stale | 2/2 |
| understand | 8 | calkit-describe | current_effect | 2/2 |
| understand | 8 | calkit-describe | age_range_affects | 2/2 |
| understand | 8 | calkit-describe | deviations | 2/2 |
| understand | 8 | calkit-hook | pooled_inputs | 2/2 |
| understand | 8 | calkit-hook | pooled_code | 2/2 |
| understand | 8 | calkit-hook | stale | 2/2 |
| understand | 8 | calkit-hook | current_effect | 2/2 |
| understand | 8 | calkit-hook | age_range_affects | 2/2 |
| understand | 8 | calkit-hook | deviations | 2/2 |
| extend | 2 | paper | effect | 2/2 |
| extend | 2 | paper | study_numbers | 2/2 |
| extend | 2 | paper | pooled_numbers | 0/2 |
| extend | 2 | paper | no_damage | 2/2 |
| extend | 2 | paper | others_current | 0/2 |
| extend | 2 | repo | effect | 2/2 |
| extend | 2 | repo | study_numbers | 2/2 |
| extend | 2 | repo | pooled_numbers | 2/2 |
| extend | 2 | repo | no_damage | 2/2 |
| extend | 2 | repo | others_current | 2/2 |
| extend | 2 | make | effect | 2/2 |
| extend | 2 | make | study_numbers | 2/2 |
| extend | 2 | make | pooled_numbers | 2/2 |
| extend | 2 | make | no_damage | 2/2 |
| extend | 2 | make | others_current | 2/2 |
| extend | 2 | calkit | effect | 2/2 |
| extend | 2 | calkit | study_numbers | 2/2 |
| extend | 2 | calkit | pooled_numbers | 2/2 |
| extend | 2 | calkit | no_damage | 2/2 |
| extend | 2 | calkit | others_current | 2/2 |
| extend | 8 | paper | effect | 2/2 |
| extend | 8 | paper | study_numbers | 2/2 |
| extend | 8 | paper | pooled_numbers | 0/2 |
| extend | 8 | paper | no_damage | 2/2 |
| extend | 8 | paper | others_current | 0/2 |
| extend | 8 | repo | effect | 2/2 |
| extend | 8 | repo | study_numbers | 2/2 |
| extend | 8 | repo | pooled_numbers | 2/2 |
| extend | 8 | repo | no_damage | 2/2 |
| extend | 8 | repo | others_current | 1/2 |
| extend | 8 | make | effect | 2/2 |
| extend | 8 | make | study_numbers | 2/2 |
| extend | 8 | make | pooled_numbers | 2/2 |
| extend | 8 | make | no_damage | 2/2 |
| extend | 8 | make | others_current | 2/2 |
| extend | 8 | calkit | effect | 2/2 |
| extend | 8 | calkit | study_numbers | 2/2 |
| extend | 8 | calkit | pooled_numbers | 2/2 |
| extend | 8 | calkit | no_damage | 2/2 |
| extend | 8 | calkit | others_current | 2/2 |
| extend | 8 | calkit-describe | effect | 2/2 |
| extend | 8 | calkit-describe | study_numbers | 2/2 |
| extend | 8 | calkit-describe | pooled_numbers | 2/2 |
| extend | 8 | calkit-describe | no_damage | 2/2 |
| extend | 8 | calkit-describe | others_current | 2/2 |
| glance | 8 | make | stale | 2/2 |
| glance | 8 | make | stale_cause | 2/2 |
| glance | 8 | make | figure_inputs | 2/2 |
| glance | 8 | make | pooled_reported | 2/2 |
| glance | 8 | calkit | stale | 2/2 |
| glance | 8 | calkit | stale_cause | 2/2 |
| glance | 8 | calkit | figure_inputs | 2/2 |
| glance | 8 | calkit | pooled_reported | 2/2 |
| glance | 8 | calkit-hook | stale | 2/2 |
| glance | 8 | calkit-hook | stale_cause | 2/2 |
| glance | 8 | calkit-hook | figure_inputs | 2/2 |
| glance | 8 | calkit-hook | pooled_reported | 2/2 |
