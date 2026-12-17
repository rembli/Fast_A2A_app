# Team Desk: business agents

A foundational agent that teams turn into **business agents**: stored configurations, each with its own card, owner,
access groups and A2A endpoint. This is what the AI Hub's Agent Library creates when someone adds an agent "based on"
this one. No LLM, no API key.

```
examples/business-agent/
├── agent.py   # config schema, validate hook, card, invoke (reads get_business_agent)
└── main.py    # SQLite store, mount_a2a + mount_business_agents, optional Entra sign-in
```

## Run it

```bash
uvicorn main:app --app-dir examples/business-agent --reload --port 8000
```

Without `ENTRA_CLIENT_ID` / `ENTRA_TENANT_ID` everything is open. Tasks and business agents are kept in
`data/a2a.db` and survive a restart.

## Try it

In the chat UI at http://localhost:8000/:

```
/create ops-desk team=Ops queue=OPS
/agents
```

Point an A2A client (or the UI's agent URL) at `http://localhost:8000/ops-desk/a2a` and ask something: the answer
uses the Ops desk's configuration. Change it there with `/settings greeting Servus`, and show it with `/config`.

The same through the Library contract, as the AI Hub does it:

```bash
curl localhost:8000/.well-known/business-config-schema.json
curl -X POST localhost:8000/hr-desk -H 'content-type: application/json' \
  -d '{"agentCard": {"name": "HR Desk"}, "businessConfig": {"business_config_value": {"team": "HR", "queue": "HR"}}}'
curl localhost:8000/hr-desk                       # cards + config, with an ETag
curl localhost:8000/hr-desk/.well-known/agent.json
```

A queue the agent does not know (`"queue": "XX"`) is refused by `check_config` with a 400. That is the agent's own
check, which runs after the schema check.

## What the code does

- `agent.py` declares only what is specific to the agent: `CONFIG_SCHEMA` (the form and the validation, with defaults),
  `check_config` (the semantic check), and `invoke`, which reads the active business agent with
  `get_business_agent(context)`. Helpers use `current_business_agent()`.
- `main.py` builds one A2A app and hands it to both `mount_a2a` (the foundational agent at `/a2a`) and
  `mount_business_agents` (everything else). The business agents are stored next to the tasks, on the same SQLite
  connection.
