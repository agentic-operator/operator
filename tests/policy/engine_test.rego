# The engine's answers (docs/DESIGN.md#the-decision-policy), against small flows.
#
# The catalog is the real one (loaded at data.agentic.catalog); each test swaps in the flow it
# needs, so what is tested is the engine's reading of a flow, not one flow.
package agentic.engine_test

import data.agentic.engine

flow := {
	"transitions": [
		{
			"name": "approve-plan",
			"from": "plan-proposed",
			"event": "approval-command",
			"when": {"advance": "onComment"},
			"requires": "approver",
			"as": "actor",
			"approves": true,
			"to": "plan-approved",
		},
		{
			"name": "start-approved-plan",
			"from": ["plan-approved"],
			"event": ["commented", "relabelled"],
			"requires": "member",
			"as": "actor",
			"to": "step-running",
			"run": "first-step",
		},
		{
			"name": "step-finished",
			"from": "step-running",
			"event": "reported-done",
			"when": {"next-step": ["exists"]},
			"to": "step-done",
		},
	],
	"ignore": [{
		"name": "turn-in-progress",
		"in": ["planning", "step-running"],
		"event": ["commented", "relabelled", "approval-command"],
	}],
}

facts := {"approval": "required", "advance": "onComment", "plan": "proposed", "next-step": "none"}

ask(state, event, f) := d if {
	d := engine.decision with data.agentic.flow as flow
		with input as {"state": state, "event": event, "facts": f}
}

ask_as(state, event, f, person) := d if {
	d := engine.decision with data.agentic.flow as flow
		with input as {"state": state, "event": event, "facts": f, "person": person}
}

approver := {"basis": "role", "role": "approver"}

test_a_rule_no_person_causes_moves_at_once if {
	d := ask("step-running", "reported-done", object.union(facts, {"plan": "in-progress", "next-step": "exists"}))
	d.outcome == "move"
	d.rule == "step-finished"
	d.to == "step-done"
	d.run == null
}

test_a_rule_that_rests_on_a_person_asks_for_their_standing_first if {
	d := ask("plan-proposed", "approval-command", facts)
	d == {"outcome": "needs-person", "rule": "approve-plan", "as": "actor", "requires": "approver"}
}

test_a_person_who_holds_the_role_moves_it if {
	d := ask_as("plan-proposed", "approval-command", facts, approver)
	d.outcome == "move"
	d.rule == "approve-plan"
	d.approves == true
	d.to == "plan-approved"
}

test_a_role_above_the_one_required_counts if {
	d := ask_as("plan-proposed", "approval-command", facts, {"basis": "role", "role": "owner"})
	d.outcome == "move"
}

test_a_role_below_the_one_required_is_refused if {
	d := ask_as("plan-proposed", "approval-command", facts, {"basis": "role", "role": "member"})
	d.outcome == "refuse"
	d.why == "role"
	d.requires == "approver"
	d.person.role == "member"
}

test_a_role_the_catalog_does_not_know_is_refused if {
	d := ask_as("plan-proposed", "approval-command", facts, {"basis": "role", "role": "admin"})
	d.outcome == "refuse"
}

test_a_lookup_that_failed_is_refused_and_says_so if {
	d := ask_as("plan-proposed", "approval-command", facts, {"basis": "lookup-failed"})
	d.outcome == "refuse"
	d.why == "lookup-failed"
}

test_nobody_recorded_is_refused if {
	d := ask_as("plan-proposed", "approval-command", facts, {"basis": "absent"})
	d.outcome == "refuse"
	d.why == "absent"
}

test_an_unattributed_act_is_refused_where_attribution_is_required if {
	person := {"basis": "unattributed", "attribution-required": true}
	d := ask_as("plan-approved", "relabelled", facts, person)
	d.outcome == "refuse"
	d.why == "unattributed"
}

test_an_unattributed_act_is_accepted_where_the_workspace_says_so if {
	person := {"basis": "unattributed", "attribution-required": false}
	d := ask_as("plan-approved", "relabelled", facts, person)
	d.outcome == "move"
	d.run == "first-step"
}

test_a_basis_the_engine_does_not_know_is_refused if {
	d := ask_as("plan-proposed", "approval-command", facts, {"basis": "trust-me", "role": "owner"})
	d.outcome == "refuse"
	d.why == "unknown"
}

test_an_ignore_rule_answers_with_its_name if {
	d := ask("planning", "commented", facts)
	d.outcome == "ignore"
	d.rule == "turn-in-progress"
}

test_a_fact_outside_when_does_not_apply if {
	d := ask("plan-proposed", "approval-command", object.union(facts, {"advance": "automatic"}))
	d.outcome == "error"
}

test_nothing_answering_is_an_error_not_a_silence if {
	d := ask("failed", "commented", facts)
	d.outcome == "error"
	d.why == "no rule of the flow answers this"
}

test_two_rules_answering_is_an_error_naming_both if {
	twice := {"transitions": array.concat(flow.transitions, [object.union(flow.transitions[0], {"name": "approve-again"})])}
	d := engine.decision with data.agentic.flow as twice
		with input as {"state": "plan-proposed", "event": "approval-command", "facts": facts}
	d.outcome == "error"
	{r | some r in d.rules} == {"approve-plan", "approve-again"}
}

test_a_malformed_flow_answers_nothing_rather_than_failing if {
	d := engine.decision with data.agentic.flow as "not a flow"
		with input as {"state": "new", "event": "created", "facts": facts}
	d.outcome == "error"
}

test_a_refused_approval_says_it_was_an_approval if {
	d := ask_as("plan-proposed", "approval-command", facts, {"basis": "role", "role": "member"})
	d.approves == true
}

test_the_facts_a_flow_reads_are_the_ones_its_rules_test if {
	read := engine.facts_read with data.agentic.flow as flow
	read == {"advance", "next-step"}
}

test_guidance_lists_what_a_person_can_move_and_what_it_needs if {
	g := engine.guidance with data.agentic.flow as flow
		with input as {"state": "plan-approved", "facts": facts}
	{x.event | some x in g} == {"commented", "relabelled"}
	every x in g {
		x.rule == "start-approved-plan"
		x.requires == "member"
		x.run == "first-step"
	}
}

test_guidance_leaves_out_what_is_ignored if {
	g := engine.guidance with data.agentic.flow as flow
		with input as {"state": "planning", "facts": facts}
	g == []
}

test_guidance_leaves_out_an_event_that_cannot_happen_here if {
	g := engine.guidance with data.agentic.flow as flow
		with input as {"state": "plan-proposed", "facts": object.union(facts, {"approval": "not-required"})}
	g == []
}
