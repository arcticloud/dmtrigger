# Panel design rules

The panel is for a creator or a small-business owner, not for a developer. They think in conversations: someone comments,
gets a message, taps a button, receives something. Every screen should look like that conversation, not like a database.

- **Neutral interface, colour means a kind of step.** Hues in `src/ui/tokens.css` (`--trigger`, `--message`, `--question`,
  `--logic`, `--delay`, `--action`, `--end`) belong to flow steps and to charts about them. Primary buttons are
  ivory/ink. No gradients, no glow, no glass, no decorative colour, no emoji as icons, no uppercase letter-spaced labels.
- **Use `src/ui`.** Buttons, fields, dialogs, menus, toasts, confirm, empty states, skeletons and avatars exist. Extend them there
  instead of making a second version. Page CSS lives next to the page and uses tokens only. Both themes must work.
- **People have names.** Show `first_name` or `@username`, never a numeric id, a JSON key, a nonce or a raw error code. Ids may
  appear in one "Technical details" disclosure.
- **Words.** Plain sentences a friend would say, in English and Russian. No jargon: "step" and not "node", "button press" and not
  "postback", "person" and not "entity". Say what happens and what to do next. Never use an em dash. Every text goes through
  `messages({en, ru})`, and Russian must read as if written first in Russian.
- **States.** Every list and form has loading (skeleton of the same shape), empty (explains what will appear and offers the first
  action), error (what happened, retry), and saving. Destructive actions ask through `useFeedback().confirm`.
- **Density.** 14 px body, generous line height, 8 px spacing grid, radii from tokens. Cards only where a thing is an object;
  otherwise use lines and space. One primary button per view.
- **Keyboard and phone.** Everything reachable by keyboard with a visible focus; layouts work from 390 px.
- **Motion** only explains a change: 150 to 250 ms, `--ease`, respects `prefers-reduced-motion`.

Look at your work: `python -m dmtrigger.cli demo` (from `src/`, with `--lang en|ru --port N --static ../webui/dist`) seeds a realistic
account and prints a sign-in link.
