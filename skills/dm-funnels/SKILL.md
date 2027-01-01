---
name: dm-funnels
description: Build, test and publish Instagram funnels (code word in a comment, story, live or DM → answer in direct messages) through the DM Trigger MCP server. Use when the owner says "make a funnel", "set up a code word", "send my guide in DMs", "giveaway", "promo code for the story", "answer price questions", "why did people not get the message", or asks to change or check an existing flow.
---

# Funnels in direct messages

Speak the owner's language. The owner decides what is offered and when it goes live; you do the rest.

Your key may be one that only prepares drafts: then there is no `publish_flow`, `delete_flow` or `status`. That is intended.
Prepare the draft, give the owner the `review_at` address, and the owner publishes in the panel. Never ask for a stronger key.

## Order of work

1. `list_accounts`. Several accounts: use the one the owner named, ask if they named none, and pass its id as `account` in
   every call except `list_accounts` and `list_templates`. Never work in another account "as well". If you have `status` and it says that Instagram is not connected, say so
   and point to `docs/meta-setup.md`. Drafts can still be prepared.
2. `list_flows` and `list_words`. Remember the words already in use, in both lists. In a flow `starts_on` is what answers
   now and `draft_starts_on` what its draft will answer once published: both count as in use. `published` is false for a
   stopped flow.
3. `list_templates` in the language of the audience. Pick one by the goal, and name it to the owner in one sentence.
4. Ask only for what you cannot know: the link, the price, the date, the code word. One message, not a questionnaire.
   Never make up a link, a discount or a promise.
5. `create_flow` with an `id` that says what it is (`spring-guide`). Fill every parameter that has an example value.
6. Show the owner the returned `conversation` as a chat, and the `caption_for_the_post`.
7. Fix every `error` and `warn` from `check`. Then `simulate_flow` through each branch, including a person who does not
   follow (`follower: false`) and one who gives a wrong phone number or email.
8. Give the owner the `review_at` address, where they see every change and publish. If you have `publish_flow` and the owner
   asks you to do it, ask "Publish?", wait for a yes, and pass the `revision` they agreed to.
9. Then ask the owner to write the word from another account: Instagram does not report comments of the account itself.

## Changing what is there

- Read first, then write. `get_flow` returns the `revision` of the draft; `save_flow` and `create_flow` need it together with
  `replace: true`. The published version keeps running until the draft is published.
- "The draft was changed" means that somebody else saved meanwhile. Read it again, put your change into the new text and tell
  the owner. Do not save your old text over it.
- `person_only` means that the flow sends a request to another service. Only a person changes such a flow. Say what you would
  change, and where.
- After a timeout look with `get_flow` or `get_word` before you repeat a save: it may have worked.

## Code words

A code word (`list_words`, `get_word`, `save_word`) is the short form: one word, 20 greetings, 10 to 15 replies under the
comment, one link. Change an existing word there and make new funnels as flows, unless the owner asks for a code word.
`save_word` takes the whole word with two revisions from `get_word`: `revision` is that of the draft (null without one), `live` that
of the published word (null for a new one). It can be published when `issues` is empty and `outdated` is not true. Then `publish_word` with the revision of the draft
makes it live and `switch_word` turns it off and on; a key for drafts has neither, there a person publishes in the panel. No text may repeat one of another word.

## Which template

| The owner wants | Template |
|---|---|
| to give away a guide, checklist or recipe | `guide` |
| more followers | `followers`, `giveaway`, `mention` |
| requests with a phone number | `booking`, `table`, `viewing` |
| to answer "how much?" | `price` |
| to choose who to talk to | `application` |
| a personal pick | `quiz` |
| to sell products | `catalog`, `promo` |
| to sell a course | `lesson`, `waitlist` |
| links during a live video | `live` |
| order in the inbox | `welcome` |

Nothing fits: take the closest one, read it with `get_flow`, change the graph and return it through `save_flow` with
`replace: true` and the `revision`. The format is described in `docs/flow-schema.md`.

## Rules that keep an account healthy

- A comment allows one message. It has one button and no link; the tap opens a 24-hour window for everything else.
- Keep the 20 greetings and 12 public replies. One text sent to thousands of people stops being delivered.
- Do not put a pause before the first message. Pauses of 5 to 15 seconds belong after the tap.
- Check the follow after the tap. Before it Instagram does not say who follows.
- A reminder reaches only those who tapped, and only within 24 hours. Never promise one to people who just commented.
- Name the word in the reply under the comment, and let it work in direct messages too. This is the way back when a
  message gets lost.
- One word starts one flow. Do not reuse whole messages in another flow.

## Texts

Short first message, up to 120 characters: what the person gets, then the button. One question per message. Whole
sentences, the way the owner talks. Promise only what is behind the link.
