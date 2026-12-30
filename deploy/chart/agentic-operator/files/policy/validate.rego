# Whether a flow is valid (README.md#validation). Owned by the operator.
#
# A flow is data in a closed vocabulary, so it can be checked completely before it decides
# anything: every name against the catalog, the shape of every rule, and then -- by trying every
# combination of state and facts a conversation can reach -- that exactly one rule answers every
# event, that every rule can apply, that every move lands where it can hold, and that nothing
# goes round forever with nobody watching.
#
# errors: one {code, message} per problem. messages: the messages alone, sorted, for people.
#
# The shape of the flow is checked first, and what it does only once its shape is sound: a
# misspelt state would otherwise also show up as every event it fails to answer.
package agentic.validate

import data.agentic.engine

catalog := data.agentic.catalog

flow := data.agentic.flow

errors := shape if {
	count(shape) > 0
} else := flow_errors

messages := sort([e.message | some e in errors])

err(code, message) := {"code": code, "message": message}

states := object.keys(catalog.states)

events := object.keys(catalog.events)

running(state) if catalog.states[state].kind == "running"

names(set) := concat(", ", sort(set))

# === the shape of the flow ===================================================================

shape contains err("flow-shape", "the flow must be a mapping with transitions, and optionally ignore") if {
	not is_object(flow)
}

shape contains err("unknown-field", sprintf("the flow has a field %q; a flow has transitions and ignore", [k])) if {
	is_object(flow)
	some k, _ in flow
	not k in {"transitions", "ignore"}
}

shape contains err("flow-shape", "transitions must be a list of at least one transition") if {
	is_object(flow)
	not nonempty_list(object.get(flow, "transitions", null))
}

shape contains err("flow-shape", "ignore must be a list") if {
	is_object(flow)
	"ignore" in object.keys(flow)
	not is_array(flow.ignore)
}

nonempty_list(x) if {
	is_array(x)
	count(x) > 0
}

# Every rule, with where it is: transitions and ignore rules are checked alike where they can be.
entries contains {"kind": "transition", "index": i, "rule": t} if {
	is_object(flow)
	is_array(object.get(flow, "transitions", null))
	some i, t in flow.transitions
}

entries contains {"kind": "ignore", "index": i, "rule": r} if {
	is_object(flow)
	is_array(object.get(flow, "ignore", null))
	some i, r in flow.ignore
}

word(e) := "transition" if e.kind == "transition"

word(e) := "ignore rule" if e.kind == "ignore"

label(e) := sprintf("%s %s", [word(e), e.rule.name]) if {
	is_object(e.rule)
	is_string(e.rule.name)
} else := sprintf("%s #%d", [word(e), e.index + 1])

fields(e) := {"name", "description", "from", "event", "when", "to", "run", "as", "requires", "approves"} if {
	e.kind == "transition"
}

fields(e) := {"name", "description", "in", "event", "when"} if e.kind == "ignore"

state_field(e) := "from" if e.kind == "transition"

state_field(e) := "in" if e.kind == "ignore"

transition(e) if {
	e.kind == "transition"
	is_object(e.rule)
}

has(e, field) if field in object.keys(e.rule)

shape contains err("rule-shape", sprintf("%s must be a mapping", [label(e)])) if {
	some e in entries
	not is_object(e.rule)
}

# A field the format does not have is never ignored: a misspelt requires would otherwise leave a
# transition that anyone may cause.
shape contains err("unknown-field", sprintf("%s has a field %q it does not understand; it may have %s", [label(e), k, names(fields(e))])) if {
	some e in entries
	is_object(e.rule)
	some k, _ in e.rule
	not k in fields(e)
}

valid_name(rule) if {
	is_string(rule.name)
	regex.match(`^[a-z][a-z0-9]*(-[a-z0-9]+)*$`, rule.name)
}

shape contains err("bad-name", sprintf("%s needs a name: lower-case words joined by hyphens", [label(e)])) if {
	some e in entries
	is_object(e.rule)
	not valid_name(e.rule)
}

shape contains err("duplicate-name", sprintf("more than one rule is named %s", [name])) if {
	some name in {n | some e in entries; is_object(e.rule); n := e.rule.name; is_string(n)}
	count([1 | some e in entries; is_object(e.rule); e.rule.name == name]) > 1
}

# A name or a non-empty list of names.
names_list(x) if is_string(x)

names_list(x) if {
	nonempty_list(x)
	every v in x {
		is_string(v)
	}
}

listed(e, field) := engine.as_list(e.rule[field]) if names_list(e.rule[field])

shape contains err("missing-field", sprintf("%s needs %s: the state or states it applies in", [label(e), state_field(e)])) if {
	some e in entries
	is_object(e.rule)
	not names_list(object.get(e.rule, state_field(e), null))
}

shape contains err("unknown-state", sprintf("%s: %s %q is not a state; the states are %s", [label(e), state_field(e), s, names(states)])) if {
	some e in entries
	is_object(e.rule)
	some s in listed(e, state_field(e))
	not s in states
}

shape contains err("missing-field", sprintf("%s needs event: the event or events it answers", [label(e)])) if {
	some e in entries
	is_object(e.rule)
	not names_list(object.get(e.rule, "event", null))
}

shape contains err("unknown-event", sprintf("%s: event %q is not an event; the events are %s", [label(e), ev, names(events)])) if {
	some e in entries
	is_object(e.rule)
	some ev in listed(e, "event")
	not ev in events
}

kinds(e) := {catalog.events[ev].kind | some ev in listed(e, "event"); ev in events}

# Who a transition rests on, and whether it may run anything, depend on the kind of event: a
# transition answers one kind. An ignore rule does neither, and may mix them.
shape contains err("mixed-events", sprintf("%s answers events of different kinds (%s); give each kind its own transition", [label(e), names(kinds(e))])) if {
	some e in entries
	transition(e)
	count(kinds(e)) > 1
}

# Where an event can happen at all, from the catalog alone. Whether it does, with which facts,
# is the graph's to say (below).
can_occur_in(ev, state) if {
	is_array(catalog.events[ev]["occurs-in"])
	state in catalog.events[ev]["occurs-in"]
}

can_occur_in(ev, _) if catalog.events[ev]["occurs-in"] == "any"

can_occur_in(ev, state) if {
	catalog.events[ev].kind == "integrity"
	state != "new"
}

can_occur_in(ev, state) if {
	catalog.events[ev].kind == "after-turn"
	not catalog.states[state].kind in {"running", "initial"}
}

shape contains err("impossible-event", sprintf("%s: %s cannot occur in %s", [label(e), ev, s])) if {
	some e in entries
	is_object(e.rule)
	some ev in listed(e, "event")
	ev in events
	some s in listed(e, state_field(e))
	s in states
	not can_occur_in(ev, s)
}

shape contains err("bad-when", sprintf("%s: when must be a mapping of facts to values", [label(e)])) if {
	some e in entries
	is_object(e.rule)
	has(e, "when")
	not is_object(e.rule.when)
}

shape contains err("unknown-fact", sprintf("%s: when %q is not a fact; the facts are %s", [label(e), f, names(object.keys(catalog.facts))])) if {
	some e in entries
	is_object(e.rule)
	is_object(object.get(e.rule, "when", {}))
	some f, _ in object.get(e.rule, "when", {})
	not f in object.keys(catalog.facts)
}

shape contains err("unknown-value", sprintf("%s: when %s %v is not one of its values: %s", [label(e), f, v, concat(", ", catalog.facts[f].values)])) if {
	some e in entries
	is_object(e.rule)
	is_object(object.get(e.rule, "when", {}))
	some f, wanted in object.get(e.rule, "when", {})
	f in object.keys(catalog.facts)
	some v in engine.as_list(wanted)
	not v in catalog.facts[f].values
}

shape contains err("missing-field", sprintf("%s needs to: the state it moves to", [label(e)])) if {
	some e in entries
	transition(e)
	not is_string(object.get(e.rule, "to", null))
}

shape contains err("unknown-state", sprintf("%s: to %q is not a state; the states are %s", [label(e), e.rule.to, names(states)])) if {
	some e in entries
	transition(e)
	is_string(e.rule.to)
	not e.rule.to in states
}

shape contains err("bad-target", sprintf("%s moves to new, which is only where a conversation starts", [label(e)])) if {
	some e in entries
	transition(e)
	e.rule.to == "new"
}

shape contains err("unknown-run", sprintf("%s: run %v is not something that runs; those are %s", [label(e), e.rule.run, names(object.keys(catalog.runs))])) if {
	some e in entries
	transition(e)
	has(e, "run")
	not e.rule.run in object.keys(catalog.runs)
}

shape contains err("missing-run", sprintf("%s moves to %s, so it needs run: what starts there", [label(e), e.rule.to])) if {
	some e in entries
	transition(e)
	is_string(e.rule.to)
	running(e.rule.to)
	not has(e, "run")
}

shape contains err("misplaced-run", sprintf("%s: run %s starts a turn in %s, so it must move to %s", [label(e), e.rule.run, catalog.runs[e.rule.run].into, catalog.runs[e.rule.run].into])) if {
	some e in entries
	transition(e)
	is_string(e.rule.to)
	e.rule.to != catalog.runs[e.rule.run].into
}

shape contains err("misplaced-run", sprintf("%s: a turn outcome or an edited thread only records where the conversation goes; what runs next is answered on turn-ended", [label(e)])) if {
	some e in entries
	transition(e)
	has(e, "run")
	some kind in kinds(e)
	kind in {"turn-outcome", "integrity"}
}

shape contains err("misplaced-move", sprintf("%s: a person's act in %s can only be ignored; the turn running there moves the conversation when it ends", [label(e), s])) if {
	some e in entries
	transition(e)
	"person" in kinds(e)
	some s in listed(e, "from")
	s in states
	running(s)
}

# A turn's end is the only thing that moves a running conversation, and no person's act may:
# ignored, it would leave the conversation running with nothing running, for good.
shape contains err("ignored-turn-end", sprintf("%s ignores %s in %s, where it ends the turn: the conversation would stay in %s with nothing running", [label(e), ev, s, s])) if {
	some e in entries
	e.kind == "ignore"
	some s in listed(e, "in")
	s in states
	running(s)
	some ev in listed(e, "event")
	ev in events
	catalog.events[ev].kind in {"turn-outcome", "integrity"}
	can_occur_in(ev, s)
}

# Whose standing a transition rests on: needed when a person causes it or it runs something.
needs_standing(e) if "person" in kinds(e)

needs_standing(e) if has(e, "run")

shape contains err("missing-requirement", sprintf("%s needs %s: %s", [label(e), field, why])) if {
	some e in entries
	transition(e)
	needs_standing(e)
	some field, why in {
		"as": "whose standing it rests on",
		"requires": "the least role that person must hold",
	}
	not has(e, field)
}

# A requirement that never applies is a control that does not control.
shape contains err("idle-requirement", sprintf("%s: %s does nothing here, since no person causes it and it runs nothing", [label(e), field])) if {
	some e in entries
	transition(e)
	not needs_standing(e)
	some field in ["as", "requires"]
	has(e, field)
}

shape contains err("unknown-as", sprintf("%s: as %v is not someone a transition can rest on; those are %s", [label(e), e.rule.as, names(object.keys(catalog.as))])) if {
	some e in entries
	transition(e)
	has(e, "as")
	not e.rule.as in object.keys(catalog.as)
}

shape contains err("unknown-role", sprintf("%s: requires %v is not a role; the roles are %s", [label(e), e.rule.requires, concat(", ", [r.name | some r in catalog.roles])])) if {
	some e in entries
	transition(e)
	has(e, "requires")
	not engine.rank(e.rule.requires)
}

shape contains err("misplaced-as", sprintf("%s: as %s needs a person's act, and its events have none", [label(e), e.rule.as])) if {
	some e in entries
	transition(e)
	catalog.as[e.rule.as]["person-events-only"] == true
	kinds(e) != {"person"}
}

shape contains err("below-floor", sprintf("%s requires %s, below the least any flow may require: %s", [label(e), e.rule.requires, catalog.floor.requires])) if {
	some e in entries
	transition(e)
	engine.rank(e.rule.requires) < engine.rank(catalog.floor.requires)
}

shape contains err("below-floor", sprintf("%s approves a plan, so it must require at least %s", [label(e), catalog.floor.approves])) if {
	some e in entries
	transition(e)
	e.rule.approves == true
	engine.rank(e.rule.requires) < engine.rank(catalog.floor.approves)
}

shape contains err("bad-approves", sprintf("%s: approves is true or false", [label(e)])) if {
	some e in entries
	transition(e)
	has(e, "approves")
	not is_boolean(e.rule.approves)
}

shape contains err("misplaced-approves", sprintf("%s approves a plan, so it answers approval-command and nothing else", [label(e)])) if {
	some e in entries
	transition(e)
	e.rule.approves == true
	some ev in listed(e, "event")
	ev != "approval-command"
}

# === what the flow does, everywhere a conversation can be ====================================
#
# A node is a state with the facts that hold there: the plan and its next step, whether someone
# approved the plan, and the workspace's settings. `after` marks a node a turn outcome just moved
# to, where turn-ended is still to be answered. Every fact has a handful of values, so every node
# can be tried, and what the flow does from new is the graph of the moves between them.

# The plan and what goes with it: next only matters while the plan is in progress, and only an
# approved, started or finished plan can have been approved.
plan_shapes := [
	{"plan": "none", "next": "none", "approver": "none"},
	{"plan": "proposed", "next": "none", "approver": "none"},
	{"plan": "approved", "next": "none", "approver": "recorded"},
	{"plan": "in-progress", "next": "exists", "approver": "recorded"},
	{"plan": "in-progress", "next": "exists", "approver": "none"},
	{"plan": "in-progress", "next": "none", "approver": "recorded"},
	{"plan": "in-progress", "next": "none", "approver": "none"},
	{"plan": "complete", "next": "none", "approver": "recorded"},
	{"plan": "complete", "next": "none", "approver": "none"},
]

after_flags(state) := [false] if running(state)

after_flags(state) := [false, true] if not running(state)

nodes contains node if {
	some state in states
	some shape in plan_shapes
	some approval in catalog.facts.approval.values
	some advance in catalog.facts.advance.values
	some after in after_flags(state)
	node := object.union(shape, {"state": state, "approval": approval, "advance": advance, "after": after})
}

id(node) := sprintf("%s|%s|%s|%s|%s|%s|%v", [
	node.state, node.plan, node.next, node.approver, node.approval, node.advance, node.after,
])

node_by_id := {id(node): node | some node in nodes}

facts_of(node) := {
	"approval": node.approval,
	"advance": node.advance,
	"plan": node.plan,
	"next-step": node.next,
}

describe(node) := sprintf("approval %s, advance %s, plan %s, next-step %s%s", [
	node.approval, node.advance, node.plan, node.next, after_text(node),
])

after_text(node) := ", just after a turn" if node.after

else := ""

# The engine's reading of every event at every node, computed once.
answers := {sprintf("%s#%s", [id(node), ev]): engine.matching(node.state, ev, facts_of(node)) |
	some node in nodes
	some ev in events
}

answer(node, ev) := answers[sprintf("%s#%s", [id(node), ev])]

person_events(node) := {ev |
	some ev in events
	catalog.events[ev].kind == "person"
	engine.occurs(ev, node.state, facts_of(node))
}

outcome_events(node) := {ev |
	some ev in events
	catalog.events[ev].kind == "turn-outcome"
	node.state in catalog.events[ev]["occurs-in"]
}

# What the operator is about to act on at this node: turn-ended just after a turn, a person's
# act otherwise.
triggers(node) := {"turn-ended"} if node.after

triggers(node) := person_events(node) if not node.after

moves(node, ev) if {
	found := answer(node, ev)
	count(found) == 1
	found[0].kind == "transition"
}

# thread-edited comes from the operator just before it carries out a move -- in any state but new,
# where the flow answers no edit (the operator refuses to start a turn on one instead) -- and from
# a running turn's runner, which a runner older than v0.15.0-dev may still report.
integrity(node) := {"thread-edited"} if running(node.state)

else := {"thread-edited"} if {
	node.state != "new"
	some ev in triggers(node)
	moves(node, ev)
} else := set()

possible(node) := triggers(node) | integrity(node) if node.after

possible(node) := (person_events(node) | outcome_events(node)) | integrity(node) if not node.after

# --- what a move changes --------------------------------------------------------------------

effects(node, ev, rule) := object.union(completed(started(approved(written(node, ev), rule), rule), rule), {"state": rule.to})

# What the operator records when a planner's turn ends with a plan, whatever the flow then does.
written(node, ev) := object.union(node, {"plan": "proposed", "approver": "none", "next": "none"}) if {
	ev == "plan-written"
}

written(node, ev) := node if ev != "plan-written"

approved(s, rule) := object.union(s, {"plan": "approved", "approver": "recorded", "next": "none"}) if {
	rule.approves == true
}

approved(s, rule) := s if not rule.approves == true

starts(rule) if rule.run in {"first-step", "next-step"}

started(s, rule) := object.union(s, {"plan": "in-progress"}) if starts(rule)

started(s, rule) := s if not starts(rule)

completed(s, rule) := object.union(s, {"plan": "complete", "next": "none"}) if rule.to == "plan-complete"

completed(s, rule) := s if rule.to != "plan-complete"

next_options(_, rule) := {"exists", "none"} if starts(rule)

next_options(s, rule) := {s.next} if not starts(rule)

ends_turn(_, ev) if catalog.events[ev].kind == "turn-outcome"

ends_turn(node, ev) if {
	ev == "thread-edited"
	running(node.state)
}

lands_after(node, ev, rule) if {
	ends_turn(node, ev)
	not running(rule.to)
}

successors(node, ev, rule) := {n |
	s := effects(node, ev, rule)
	some nx in next_options(s, rule)
	n := object.union(s, {
		"next": next_value(s.plan, nx),
		"after": lands_after_value(node, ev, rule),
	})
}

next_value(plan, nx) := nx if plan == "in-progress"

else := "none"

lands_after_value(node, ev, rule) := true if lands_after(node, ev, rule)

else := false

# Turn outcomes, turn-ended, and thread-edited from a turn or just after one: nobody acted.
automatic(_, ev) if catalog.events[ev].kind in {"turn-outcome", "after-turn"}

automatic(node, ev) if {
	ev == "thread-edited"
	running(node.state)
}

automatic(node, ev) if {
	ev == "thread-edited"
	node.after
}

automatic_value(node, ev) := true if automatic(node, ev)

else := false

run_moves(rule) := catalog.runs[rule.run].moves if rule.run in object.keys(catalog.runs)

else := "none"

# --- the graph -----------------------------------------------------------------------------

moves_made contains {
	"from": id(node),
	"to": id(n),
	"event": ev,
	"rule": rule.name,
	"automatic": automatic_value(node, ev),
	"moves": run_moves(rule),
	"source": node,
} if {
	some node in nodes
	some ev in possible(node)
	some rule in answer(node, ev)
	rule.kind == "transition"
	is_string(rule.to)
	rule.to in states
	rule.to != "new"
	some n in successors(node, ev, rule)
}

# Just after a turn, a person may act before turn-ended is answered: the node is also reached as
# it stands.
moves_made contains {
	"from": id(node),
	"to": id(object.union(node, {"after": false})),
	"event": "",
	"rule": "",
	"automatic": false,
	"moves": "none",
	"source": node,
} if {
	some node in nodes
	node.after
}

move_graph := {id(node): {m.to | some m in moves_made; m.from == id(node)} | some node in nodes}

initial := {id(node) |
	some node in nodes
	node.state == "new"
	node.plan == "none"
	node.after == false
}

reachable := graph.reachable(move_graph, initial)

reached(node) if id(node) in reachable

state_reached(state) if {
	some node in nodes
	node.state == state
	reached(node)
}

# The moves a conversation can actually make, with the rule that makes each.
live contains m if {
	some m in moves_made
	m.from in reachable
	m.rule != ""
}

rule_named(name) := r if {
	some r in engine.rules
	r.name == name
}

# === coverage: exactly one rule answers everything that can happen ============================

flow_errors contains err("unanswered", sprintf("in %s (%s), no rule answers %s", [node.state, describe(node), ev])) if {
	some node in nodes
	reached(node)
	some ev in possible(node)
	count(answer(node, ev)) == 0
}

flow_errors contains err("ambiguous", sprintf("in %s (%s), more than one rule answers %s: %s", [node.state, describe(node), ev, names({r.name | some r in found})])) if {
	some node in nodes
	reached(node)
	some ev in possible(node)
	found := answer(node, ev)
	count(found) > 1
}

used contains rule.name if {
	some node in nodes
	reached(node)
	some ev in possible(node)
	some rule in answer(node, ev)
}

flow_errors contains err("never-applies", sprintf("%s can never apply: nothing it answers can happen where it applies", [label(e)])) if {
	some e in entries
	is_object(e.rule)
	valid_name(e.rule)
	not e.rule.name in used
	some s in listed(e, state_field(e))
	state_reached(s)
}

flow_errors contains err("unreached-state", sprintf("%s lists %s, which this flow never reaches", [label(e), s])) if {
	some e in entries
	is_object(e.rule)
	some s in listed(e, state_field(e))
	s in states
	not state_reached(s)
}

# === targets: every move lands somewhere it can hold, and rests on someone who can exist =====
#
# Each check reads a move the conversation can really make, with the facts it starts from. The
# plan as it stands once the event and any approval are recorded is what the target must fit.

landing(m, rule) := approved(written(m.source, m.event), rule)

bad_target(m, problem) := err("bad-target", sprintf("%s %s (%s)", [m.rule, problem, describe(m.source)]))

flow_errors contains bad_target(m, "moves to no-plan while a plan stands") if {
	some m in live
	rule := rule_named(m.rule)
	rule.to == "no-plan"
	landing(m, rule).plan != "none"
}

flow_errors contains bad_target(m, sprintf("moves to plan-proposed while the plan is %s", [plan])) if {
	some m in live
	rule := rule_named(m.rule)
	rule.to == "plan-proposed"
	plan := landing(m, rule).plan
	plan != "proposed"
}

flow_errors contains bad_target(m, "moves to plan-approved without an approved plan") if {
	some m in live
	rule := rule_named(m.rule)
	rule.to == "plan-approved"
	landing(m, rule).plan != "approved"
}

flow_errors contains bad_target(m, sprintf("moves to %s before any step has run", [rule.to])) if {
	some m in live
	rule := rule_named(m.rule)
	rule.to in {"step-done", "step-unfinished"}
	landing(m, rule).plan != "in-progress"
}

flow_errors contains bad_target(m, "moves to step-done where no step follows; the plan is complete there") if {
	some m in live
	rule := rule_named(m.rule)
	rule.to == "step-done"
	s := landing(m, rule)
	s.plan == "in-progress"
	s.next == "none"
}

flow_errors contains bad_target(m, "moves to plan-complete while a step remains") if {
	some m in live
	rule := rule_named(m.rule)
	rule.to == "plan-complete"
	s := landing(m, rule)
	s.plan == "in-progress"
	s.next == "exists"
}

flow_errors contains bad_target(m, "moves to plan-complete before any step has run") if {
	some m in live
	rule := rule_named(m.rule)
	rule.to == "plan-complete"
	landing(m, rule).plan in {"none", "proposed", "approved"}
}

flow_errors contains bad_target(m, "starts the first step where no plan stands") if {
	some m in live
	rule := rule_named(m.rule)
	rule.run == "first-step"
	landing(m, rule).plan == "none"
}

flow_errors contains bad_target(m, sprintf("runs %s before any step has run", [rule.run])) if {
	some m in live
	rule := rule_named(m.rule)
	rule.run in {"next-step", "same-step"}
	landing(m, rule).plan != "in-progress"
}

flow_errors contains bad_target(m, "starts the next step where none follows") if {
	some m in live
	rule := rule_named(m.rule)
	rule.run == "next-step"
	s := landing(m, rule)
	s.plan == "in-progress"
	s.next == "none"
}

flow_errors contains err("absent-person", sprintf("%s rests on plan-approver where nobody approved the plan (%s)", [m.rule, describe(m.source)])) if {
	some m in live
	rule := rule_named(m.rule)
	rule.as == "plan-approver"
	m.source.approver != "recorded"
}

flow_errors contains err("misplaced-approves", sprintf("%s approves where no plan waits for approval (%s)", [m.rule, describe(m.source)])) if {
	some m in live
	rule := rule_named(m.rule)
	rule.approves == true
	m.source.plan != "proposed"
}

# The floor on approval: where the workspace requires it, no plan starts unapproved -- or the
# workspace's approvalCommand would be a control that does not control.
flow_errors contains err("below-floor", sprintf("%s starts a plan nobody approved, though the workspace requires approval (%s)", [m.rule, describe(m.source)])) if {
	some m in live
	rule := rule_named(m.rule)
	rule.run == "first-step"
	m.source.approval == "required"
	not rule.approves == true
	m.source.approver != "recorded"
}

# === loops: nothing goes round forever with nobody watching =================================
#
# Only turn outcomes and turn-ended happen without a person. Every cycle made of them alone must
# move forward through the plan, which is bounded by its length, and must never start it over.

automatic_moves := {m | some m in live; m.automatic}

stall_graph := {n: {m.to | some m in automatic_moves; m.from == n; m.moves != "forward"} |
	some n in reachable
}

auto_graph := {n: {m.to | some m in automatic_moves; m.from == n} | some n in reachable}

# The nodes a cycle through n visits, in graph g.
cycle_of(g, n) := {x |
	some x in graph.reachable(g, g[n])
	n in graph.reachable(g, g[x])
}

stalling contains n if {
	some n, next in stall_graph
	count(next) > 0
	n in graph.reachable(stall_graph, next)
}

flow_errors contains err("loop", sprintf("with approval %s and advance %s, these rules can go round forever with nobody acting and without moving through the plan: %s", [node.approval, node.advance, names(rules)])) if {
	some n in stalling
	node := node_by_id[n]
	cycle := cycle_of(stall_graph, n)
	rules := {m.rule | some m in automatic_moves; m.moves != "forward"; m.from in cycle; m.to in cycle}
}

flow_errors contains err("loop", sprintf("with approval %s and advance %s, %s starts the work over and comes back to it with nobody acting: %s", [m.source.approval, m.source.advance, m.rule, names(rules)])) if {
	some m in automatic_moves
	m.moves == "restart"
	m.from in graph.reachable(auto_graph, {m.to})
	cycle := cycle_of(auto_graph, m.from)
	rules := {x.rule | some x in automatic_moves; x.from in cycle; x.to in cycle}
}
