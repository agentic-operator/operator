# The decision engine (docs/DESIGN.md#the-decision-policy): what happens next, read from the flow.
#
# Owned by the operator and versioned with it, like the catalog. The flow is the admin's data
# (data.agentic.flow) and this only reads it. Every answer names the rule that gave it, so a
# decision can always be traced to a line of the flow.
package agentic.engine

catalog := data.agentic.catalog

flow := data.agentic.flow

# A field that may be one value or a list of them, as a list.
as_list(x) := x if is_array(x)

as_list(x) := [x] if not is_array(x)

# Every rule of the flow -- its transitions, then its ignore rules -- with the states it answers
# in. A malformed flow or rule answers nothing here rather than failing, since OPA reads a
# built-in's type error as undefined; the validator says what is malformed, by name.
rules := array.concat(
	[object.union(t, {"kind": "transition", "states": as_list(t.from)}) |
		some t in object.get(flow, "transitions", [])
	],
	[object.union(r, {"kind": "ignore", "states": as_list(r["in"])}) |
		some r in object.get(flow, "ignore", [])
	],
)

# Whether a rule answers this event, in this state, with these facts.
applies(rule, state, event, facts) if {
	state in rule.states
	event in as_list(rule.event)
	is_object(object.get(rule, "when", {}))
	every fact, wanted in object.get(rule, "when", {}) {
		facts[fact] in as_list(wanted)
	}
}

# The rules that answer it. Exactly one should, and the validator proves that one does for
# everything a conversation can reach.
matching(state, event, facts) := [rule |
	some rule in rules
	applies(rule, state, event, facts)
]

# Whether an event can happen at all, in this state with these facts: the catalog's occurs-in
# and needs. The validator reads it the same way.
occurs(event, state, facts) if {
	spec := catalog.events[event]
	in_scope(spec, state)
	every fact, value in object.get(spec, "needs", {}) {
		facts[fact] == value
	}
}

in_scope(spec, _) if spec["occurs-in"] == "any"

in_scope(spec, state) if {
	is_array(spec["occurs-in"])
	state in spec["occurs-in"]
}

# A role's place on the ladder, least first. Undefined for a role the catalog does not know.
rank(role) := i if {
	some i, r in catalog.roles
	r.name == role
}

# --- the decision --------------------------------------------------------------------------
#
# What the operator asks about one event: input.state, input.event, input.facts -- and, once the
# rule that answers needs it, input.person: the standing of whoever the rule rests on, as
# {basis, role, attribution-required}. basis is role, lookup-failed, unattributed or absent.
#
# The answer's outcome is move, ignore, needs-person, refuse, or error -- a flow that answers
# an event with no rule or with several, which the validator rejects before it can happen.

decision := judged(
	matching(input.state, input.event, input.facts),
	object.get(input, "person", null),
)

judged(found, _) := {"outcome": "error", "why": "no rule of the flow answers this"} if {
	count(found) == 0
}

judged(found, _) := {
	"outcome": "error",
	"why": "more than one rule of the flow answers this",
	"rules": [r.name | some r in found],
} if {
	count(found) > 1
}

judged(found, person) := judge(found[0], person) if count(found) == 1

judge(rule, _) := {
	"outcome": "ignore",
	"rule": rule.name,
	"description": object.get(rule, "description", ""),
} if {
	rule.kind == "ignore"
}

judge(rule, _) := move(rule) if {
	rule.kind == "transition"
	not "requires" in object.keys(rule)
}

judge(rule, person) := {
	"outcome": "needs-person",
	"rule": rule.name,
	"as": rule.as,
	"requires": rule.requires,
} if {
	rule.kind == "transition"
	"requires" in object.keys(rule)
	person == null
}

judge(rule, person) := move(rule) if {
	rule.kind == "transition"
	"requires" in object.keys(rule)
	person != null
	stands(person, rule.requires)
}

judge(rule, person) := {
	"outcome": "refuse",
	"rule": rule.name,
	"as": rule.as,
	"requires": rule.requires,
	"approves": object.get(rule, "approves", false),
	"person": person,
	"why": refusal(person),
} if {
	rule.kind == "transition"
	"requires" in object.keys(rule)
	person != null
	not stands(person, rule.requires)
}

move(rule) := {
	"outcome": "move",
	"rule": rule.name,
	"to": rule.to,
	"run": object.get(rule, "run", null),
	"as": object.get(rule, "as", null),
	"requires": object.get(rule, "requires", null),
	"approves": object.get(rule, "approves", false),
	"description": object.get(rule, "description", ""),
}

# Whether a person meets a required role. Fail closed: anything not provably enough is not --
# a role the catalog does not know, a lookup that failed, nobody recorded.
stands(person, required) if {
	person.basis == "role"
	rank(person.role) >= rank(required)
}

# The workspace has declared, in writing, that an act nobody can be credited with is accepted
# (tracker.<driver>.requireAttributedTrigger: false).
stands(person, _) if {
	person.basis == "unattributed"
	person["attribution-required"] == false
}

refusal(person) := person.basis if {
	person.basis in {"role", "lookup-failed", "unattributed", "absent"}
} else := "unknown"

# The facts the flow's rules test. A workspace setting the flow never reads does nothing, and
# the operator says so on the workspace rather than let it look effective.
facts_read contains fact if {
	some rule in rules
	some fact, _ in object.get(rule, "when", {})
}

# --- what a person may do next -----------------------------------------------------------
#
# From input.state with input.facts: each person event the flow answers here with a move, and
# what that move needs. The operator renders it, so what people are told is what the running
# flow does, not what the default flow would.
guidance := [g |
	some event, spec in catalog.events
	spec.kind == "person"
	occurs(event, input.state, input.facts)
	found := matching(input.state, event, input.facts)
	count(found) == 1
	found[0].kind == "transition"
	g := {
		"event": event,
		"rule": found[0].name,
		"to": object.get(found[0], "to", null),
		"run": object.get(found[0], "run", null),
		"requires": object.get(found[0], "requires", null),
	}
]
