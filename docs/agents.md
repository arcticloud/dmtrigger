# Let an AI agent set up your bot

Claude Code, Codex and other programs that speak MCP can prepare flows and code words for you. The agent writes a draft,
you open it in the panel, look at what will change, and publish it. Nothing the agent writes reaches people before that.

## What an agent can and cannot do

The key of the kind **AI agent** is made for this:

| It can | It cannot |
|---|---|
| read flows, their results and code words | see conversations, contacts or bookings |
| prepare a new flow, or a change to one | publish, stop or delete a flow |
| prepare a new code word, or a change to one | publish or switch off a code word |
| check a draft and walk through it without sending anything | add an outgoing request to another service, or change a flow that has one |
| create the tags and fields a flow needs | change settings, create keys, connect an account |

If the agent changes a flow that is already published, the published version keeps running until you publish the draft.

## 1. Create a key

1. Open the panel with an owner key, then **Settings > Access keys > Create a key**.
2. Write who the key is for, for example "Claude, laptop", and choose **AI agent**.
3. If you have several accounts, choose where the key works: this account, chosen accounts, or all of them. One key is
   enough for all chosen accounts. How to link accounts is described in
   [Several accounts in one panel](meta-setup.md#several-accounts-in-one-panel).
4. The panel shows the key once, together with ready commands for Claude Code and Codex. Copy them now.

On the server the same key is made with this command, `--shared` makes it work in all linked accounts:

```sh
dmtrigger --socket /run/dmtrigger/admin.sock token create claude-laptop --scope draft
```

Give every person and every agent an own key. Then the list of keys and the list of changes show who did what, and you
can close one key without disturbing the others. The key goes only into the settings of the agent, never into a chat, a
prompt or a file of a project.

## 2. Connect the agent

The address is the address of your panel with `/api/v1/mcp` at the end. If you open the panel through an SSH tunnel, the
tunnel has to be open while the agent works.

**Claude Code**, in a terminal:

```sh
claude mcp add --transport http dmtrigger https://panel.example.com/api/v1/mcp --header "Authorization: Bearer YOUR_KEY"
```

This connects the agent in the current folder. Add `--scope user` at the end to have it in every folder.

**Codex**, in `~/.codex/config.toml`, with the key in the variable `DMTRIGGER_TOKEN`:

```toml
[mcp_servers.dmtrigger]
url = "https://panel.example.com/api/v1/mcp"
bearer_token_env_var = "DMTRIGGER_TOKEN"
```

**Other programs**: choose an MCP server over HTTP (Streamable HTTP) and give it the address and the header
`Authorization: Bearer YOUR_KEY`.

A program that can only start a local MCP server can use the command `dmtrigger mcp`. It needs Python and this repository on the
computer of the agent, takes the key from the variable `DMTRIGGER_TOKEN` and the address of the panel, without
`/api/v1/mcp`, from `DMTRIGGER_URL`.

The folder [`skills/dm-funnels`](../skills/dm-funnels/SKILL.md) holds instructions that teach an agent how a good flow looks. Copy it to
where your agent keeps its skills.

## 3. Ask for something

Say what you give away, with which word, and in which account. Put your own address in place of `<your link>`, a flow with
an example link cannot be published:

> In the account "Shop", prepare a flow for the word GUIDE. People get the link `<your link>`. Do not touch the other
> accounts.

The agent answers with the conversation people will see and with an address in your panel. Open it: the window
**Review before publishing** shows the words that start the flow, new and removed links, and every step that changed. Publish it there, or
send the agent back with your remarks.

If somebody changes the draft while you are looking at it, publishing is refused and the panel shows the new version first.

## The tools

All tools except the first two take `account`, an id from `list_accounts` or a name that only one account has. With one
account it can be left out. With several the agent has to say which one it means, and every answer names the account.

| Tool | What it does | Agent key |
|---|---|---|
| `list_accounts` | the accounts this key opens | yes |
| `list_templates` | ready flows with their parameters | yes |
| `create_flow` | a draft from a template | yes |
| `save_flow` | a draft from a whole document, see [flow-schema.md](flow-schema.md) | yes |
| `list_flows`, `get_flow`, `flow_stats` | what there is and how it works | yes |
| `check_flow`, `simulate_flow` | finds mistakes, walks through without sending | yes |
| `list_words`, `get_word` | code words, only in Instagram accounts | yes |
| `save_word` | a draft of a code word | yes |
| `status` | the connection to the messenger | editor and owner |
| `publish_flow`, `delete_flow`, `publish_word`, `switch_word` | changes what people get | editor and owner |

Every draft has a `revision`. To write over a draft the agent passes the revision it has read. If you or another agent changed
the draft meanwhile, the save is refused and the agent has to read it again, so nobody's work is lost.

An agent with an editor or owner key also gets the last two rows of the table. Such a key can read conversations and
publish at once, so give it only to an agent whose every step you watch.

## Two people, several accounts

- Each person signs in with an own key that has the level they need, and has an own key for their agent.
- With **Chosen accounts** a key opens only the accounts you tick. The agent does not learn that there are others.
- **Settings > Who changed what** lists the changes in this account with the name of the key that made them. Only an owner sees it.
- When an agent is no longer needed, close its key. It loses access in all accounts at once. If one of them does not answer at that
  moment, the panel says so.

## Without MCP

The same key works with the REST API, described in [openapi.yaml](openapi.yaml). A request looks like this:

```sh
curl -H "Authorization: Bearer $DMTRIGGER_TOKEN" https://panel.example.com/api/v1/flows
```

An agent key gets `403 forbidden` on every address that is not meant for agents.

## When something does not work

| What you see | What to do |
|---|---|
| `401` | The key is wrong or closed. Create a new one. |
| `403`, "Origin not allowed" | The program runs in a browser on another site. Only programs on a computer or a server can connect. |
| `404` for `/api/v1/mcp` | The server runs an older version, or the address lacks `/api/v1/mcp`. |
| `503` | More than eight calls at once. The agent can repeat the call after a second. |
| "Several accounts are open to this key" | Tell the agent which account you mean. |
| "The call took too long" | Part of it may be saved. Let the agent look with `get_flow` before it repeats anything. |
| `person_only` | The flow holds an outgoing request to another service. Change it in the panel yourself. |
