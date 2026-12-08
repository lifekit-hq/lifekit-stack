# A memory-budget group lives in four places

The list itself is in the repo, not here: `docs/resource-budget.md` "Changing a
budget" names all four edits (the table row plus the `Sum` / `Total` rows and the
opening paragraph's three figures - sum, burst pool, total; the group's threshold
override on the Box dashboard's "Memory by group vs budget" panel; the
`lifekit:group_memory_bytes` recording rule *twice* - its own branch and the burst
pool's `unless (...)` list; and the runbook's production-test project list). Read
it there.

What that section does not spell out (it names the two test files, not the tests):

- Which tests hold it together: in `scripts/tests/test_resource_budget.py`,
  `test_every_budget_row_is_a_recorded_group` ties the doc's rows to the rule's
  named branches and `test_box_dashboard_has_a_threshold_for_every_budget` ties
  each row's budget to the panel's threshold (two doc names differ from the
  rule's: `runners` is `CI runners`, `OS` is `OS and daemons`, mapped in
  `RULE_NAME`); in `scripts/tests/test_alert_rules.py`,
  `test_burst_pool_subtracts_every_named_group` reads the `unless` list against
  the named branches. The runbook list has no test, by its nature.
- Two gates cover what those parity tests structurally cannot. The doc's `Sum` /
  `Total` rows and the three figures in its opening paragraph are read by nothing
  else (`parse_budgets` skips them), so a group can land with every parity test
  green and the doc silently self-contradicting;
  `test_the_doc_totals_match_the_rows_they_sum` adds them up. And every other
  test reads `rules.yml` as YAML plus a regex, so a typo inside an expression
  passes them all while Prometheus rejects the file at load and keeps serving
  the previous rules - `test_prometheus_recording_rules_are_valid_promql` runs
  `promtool check rules` over the real file.
- A fifth place exists, deliberately outside that list: the
  `container-stopped-or-vanished` Grafana rule
  (`compose/observability/grafana/provisioning/alerting/rules.yml`) carries its
  own project allowlist, `project=~"compose|openclaw|docker|devclaw|dashboard|xui"`,
  which already lags the runbook's production list by backstage, identity, edge,
  reminder-bot and basket. Widening it for one newcomer only deepens that drift:
  it is its own change, with its own decision about how much retirement noise
  the rule may make.
