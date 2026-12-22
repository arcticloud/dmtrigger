---
name: dm-funnels
description: Build, test and publish Instagram funnels (code word in a comment, story, live or DM → answer in direct messages) through the DM Trigger MCP server. Use when the owner says "make a funnel", "set up a code word", "send my guide in DMs", "giveaway", "promo code for the story", "answer price questions", "why did people not get the message", or asks to change or check an existing flow.
---

# Funnels in direct messages

Speak the owner's language. The owner decides what is offered and when it goes live; you do the rest.

## Order of work

1. `status`. No Instagram connected? Say so and point to `docs/meta-setup.md`. Drafts can still be prepared.
2. `list_flows`. Remember the words already in use.
3. `list_templates` in the language of the audience. Pick one by the goal, and name it to the owner in one sentence.
4. Ask only for what you cannot know: the link, the price, the date, the code word. One message, not a questionnaire.
   Never make up a link, a discount or a promise.
5. `create_flow` with an `id` that says what it is (`spring-guide`). Fill every parameter that has an example value.
6. Show the owner the returned `conversation` as a chat, and the `caption_for_the_post`.
7. Fix every `error` and `warn` from `check`. Then `simulate_flow` through each branch, including a person who does not
   follow (`follower: false`) and one who gives a wrong phone number or email.
8. Ask: "Publish?" Call `publish_flow` only after a yes. Then ask the owner to write the word from another account:
   Instagram does not report comments of the account itself.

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
`replace: true`. The format is described in `docs/flow-schema.md`.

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
