/** Ready flows. Plain data without imports of code, so `webui/e2e/templates.py` can run every one through the server's validator. */
import type { Button, FlowSpec, MessageBlock, Trigger } from '../../types'

type Lang = 'en' | 'ru'
export interface Template {
  id: string
  title: string
  text: string
  /** Tags the flow uses; created together with it. */
  tags: { key: string; name: string }[]
  spec: Omit<FlowSpec, 'id'>
}

const say = (text: string, ...buttons: Button[]): MessageBlock[] => buttons.length ? [{ type: 'text', text }, { type: 'buttons', buttons }] : [{ type: 'text', text }]
const tap = (id: string, title: string, next: string): Button => ({ id, type: 'postback', title, next })
const link = (id: string, title: string, url: string): Button => ({ id, type: 'url', title, url })
const base = (name: string, triggers: Trigger[], nodes: FlowSpec['nodes']): Template['spec'] => ({ schema: 1, name, entry: 'start', variables: {}, triggers, nodes })
const comment = (...words: string[]): Trigger => ({ id: 'comment', type: 'comment_keyword', match: { whole_word: words, first_comment_per_user_per_post: true } })
const direct = (...words: string[]): Trigger => ({ id: 'dm', type: 'dm_keyword', match: { whole_word: words, cooldown_s: 600 } })

export function templates(lang: Lang): Template[] {
  const ru = lang === 'ru'
  const name = '{{contact.username}}'
  return [
    {
      id: 'guide', title: ru ? 'Гайд за комментарий' : 'Guide from a comment',
      text: ru ? 'Человек пишет слово под постом и получает материал в директ.' : 'Someone writes a word under your post and gets the guide in direct messages.',
      tags: [{ key: 'guide', name: ru ? 'Получил гайд' : 'Got the guide' }],
      spec: base(ru ? 'Гайд за комментарий' : 'Guide from a comment', [comment(ru ? 'гайд' : 'guide'), direct(ru ? 'гайд' : 'guide')], {
        start: { type: 'start', next: 'hello' },
        hello: { type: 'message', next: 'public', blocks: say(ru ? `Привет, ${name}! Гайд готов. Нажми на кнопку, и я его пришлю.` : `Hi ${name}! Your guide is ready. Tap the button and I will send it.`, tap('get', ru ? 'Получить гайд' : 'Send me the guide', 'wait')) },
        public: { type: 'message', delivery: 'comment_reply', when: { source: 'comment' }, blocks: say(ru ? 'Гайд уже у тебя в директе. Если сообщения не видно, загляни в «Запросы».' : 'I just sent it to your messages. If you cannot see it, look in your message requests.') },
        wait: { type: 'delay', seconds: 5, next: 'guide' },
        guide: { type: 'message', next: 'mark', blocks: say(ru ? 'Вот твой гайд. Напиши мне сюда, если появятся вопросы.' : 'Here is your guide. Write to me here if you have any questions.', link('open', ru ? 'Открыть гайд' : 'Open the guide', 'https://example.com/guide')) },
        mark: { type: 'action', actions: [{ type: 'add_tag', tag: 'guide' }], next: 'end' },
        end: { type: 'end' },
      }),
    },
    {
      id: 'followers', title: ru ? 'Подарок для подписчиков' : 'Gift for followers',
      text: ru ? 'Бот проверяет подписку и отдаёт подарок только тем, кто подписан.' : 'Check that the person follows you and give the gift only then.',
      tags: [],
      spec: base(ru ? 'Подарок для подписчиков' : 'Gift for followers', [comment(ru ? 'подарок' : 'gift'), direct(ru ? 'подарок' : 'gift')], {
        start: { type: 'start', next: 'hello' },
        hello: { type: 'message', blocks: say(ru ? `${name}, подарок уже ждёт тебя. Забираешь?` : `${name}, your gift is waiting. Do you want it?`, tap('get', ru ? 'Забираю' : 'Yes, please', 'check')) },
        check: { type: 'condition', branches: [{ when: { field: 'contact.is_follower', op: 'is_true' }, next: 'gift' }], else: 'follow' },
        gift: { type: 'message', next: 'end', blocks: say(ru ? 'Спасибо за подписку! Вот твой подарок.' : 'Thank you for following! Here is your gift.', link('open', ru ? 'Открыть подарок' : 'Open the gift', 'https://example.com/gift')) },
        follow: { type: 'message', blocks: say(ru ? 'Подарок только для подписчиков. Подпишись на страницу и нажми на кнопку, я проверю.' : 'This one is for followers only. Follow the page, then tap the button and I will check again.', tap('again', ru ? 'Подписка есть' : 'I follow you now', 'moment')) },
        moment: { type: 'delay', seconds: 3, next: 'check' },
        end: { type: 'end' },
      }),
    },
    {
      id: 'waitlist', title: ru ? 'Лист ожидания с почтой' : 'Waitlist with an email',
      text: ru ? 'Бот спрашивает почту, проверяет её и записывает человека в список.' : 'Ask for an email, check that it looks right, and put the person on the list.',
      tags: [{ key: 'waitlist', name: ru ? 'Лист ожидания' : 'Waitlist' }],
      spec: base(ru ? 'Лист ожидания с почтой' : 'Waitlist with an email', [comment(ru ? 'список' : 'waitlist'), direct(ru ? 'список' : 'waitlist')], {
        start: { type: 'start', next: 'hello' },
        hello: { type: 'message', blocks: say(ru ? `Привет, ${name}! Места открываем через неделю. Записать тебя в список?` : `Hi ${name}! We open in a week. Shall I put you on the list?`, tap('join', ru ? 'Да, запиши' : 'Yes, add me', 'ask')) },
        ask: { type: 'question', text: ru ? 'На какую почту прислать приглашение?' : 'Which email should I send the invitation to?', save_to: 'contact.email', format: 'email', retry_text: ru ? 'Кажется, в адресе опечатка. Напиши почту ещё раз, например anna@mail.ru' : 'That does not look like an email. Please write it again, for example anna@mail.com', next: 'mark' },
        mark: { type: 'action', actions: [{ type: 'add_tag', tag: 'waitlist' }], next: 'done' },
        done: { type: 'message', next: 'end', blocks: say(ru ? 'Готово, ты в списке! Ты узнаешь об открытии раньше всех.' : 'You are on the list! You will hear from me before everyone else.') },
        end: { type: 'end' },
      }),
    },
    {
      id: 'price', title: ru ? 'Вопрос о цене' : 'Price request',
      text: ru ? 'Клиент спрашивает цену, бот отвечает и передаёт заявку вам.' : 'A client asks about the price, gets an answer, and you get the lead.',
      tags: [{ key: 'lead', name: ru ? 'Заявка' : 'Lead' }],
      spec: base(ru ? 'Вопрос о цене' : 'Price request', [direct(...(ru ? ['цена', 'сколько стоит', 'прайс'] : ['price', 'how much', 'cost']))], {
        start: { type: 'start', next: 'offer' },
        offer: { type: 'message', blocks: say(ru ? 'Спасибо за интерес! Работа стоит от 9 000 ₽. С чего хочешь начать?' : 'Thanks for asking! Prices start at $90. What would you like to do first?', tap('talk', ru ? 'Обсудить проект' : 'Talk about it', 'lead'), link('work', ru ? 'Посмотреть работы' : 'See my work', 'https://example.com/work')) },
        lead: { type: 'action', actions: [{ type: 'add_tag', tag: 'lead' }, { type: 'notify_admin', text: ru ? `${name} хочет обсудить проект` : `${name} wants to talk about a project` }], next: 'soon' },
        soon: { type: 'message', next: 'end', blocks: say(ru ? 'Отлично! Расскажи в двух словах, что нужно сделать, и я отвечу тебе сегодня.' : 'Great! Tell me in a few words what you need, and I will answer today.') },
        end: { type: 'end' },
      }),
    },
    {
      id: 'welcome', title: ru ? 'Меню для нового человека' : 'First message menu',
      text: ru ? 'Новый человек пишет вам и сразу видит, с чем вы можете помочь.' : 'A new person writes to you and sees at once what you can help with.',
      tags: [],
      spec: base(ru ? 'Меню для нового человека' : 'First message menu', [{ id: 'first', type: 'welcome' }], {
        start: { type: 'start', next: 'menu' },
        menu: { type: 'message', blocks: say(ru ? 'Привет! Будем знакомы. Что тебе показать?' : 'Hi, nice to meet you! What can I show you?', tap('works', ru ? 'Примеры работ' : 'My work', 'works'), tap('price', ru ? 'Цены' : 'Prices', 'price'), tap('human', ru ? 'Написать лично' : 'Talk to me', 'human')) },
        works: { type: 'message', next: 'end', blocks: say(ru ? 'Здесь мои последние работы.' : 'Here are my latest projects.', link('open', ru ? 'Посмотреть' : 'Take a look', 'https://example.com/work')) },
        price: { type: 'message', next: 'end', blocks: say(ru ? 'Все цены на одной странице.' : 'All prices are on one page.', link('open', ru ? 'Открыть цены' : 'See prices', 'https://example.com/prices')) },
        human: { type: 'action', actions: [{ type: 'notify_admin', text: ru ? `${name} хочет поговорить лично` : `${name} wants to talk in person` }], next: 'soon' },
        soon: { type: 'message', next: 'end', blocks: say(ru ? 'Напиши свой вопрос, и я отвечу, как только освобожусь.' : 'Write your question here, and I will answer as soon as I am free.') },
        end: { type: 'end' },
      }),
    },
    {
      id: 'story', title: ru ? 'Спасибо за ответ на историю' : 'Thanks for a story reply',
      text: ru ? 'Человек ответил на историю, и вы сразу продолжаете разговор.' : 'Someone answers your story, and you keep the conversation going right away.',
      tags: [{ key: 'warm', name: ru ? 'Отвечает на истории' : 'Replies to stories' }],
      spec: base(ru ? 'Спасибо за ответ на историю' : 'Thanks for a story reply', [{ id: 'story', type: 'story_reply', match: { cooldown_s: 86400 } }], {
        start: { type: 'start', next: 'thanks' },
        thanks: { type: 'message', next: 'mark', blocks: say(ru ? `${name}, спасибо за ответ! Я читаю каждое сообщение и скоро напишу.` : `Thank you for writing, ${name}! I read every message myself and will answer soon.`) },
        mark: { type: 'action', actions: [{ type: 'add_tag', tag: 'warm' }], next: 'end' },
        end: { type: 'end' },
      }),
    },
    {
      id: 'variants', title: ru ? 'Разные приветствия' : 'Different greetings',
      text: ru ? 'Тысяча комментариев и ни одного одинакового ответа подряд.' : 'Many comments under one post, and the answers do not look copied.',
      tags: [],
      spec: base(ru ? 'Разные приветствия' : 'Different greetings', [comment(ru ? 'хочу' : 'want')], {
        start: { type: 'start', next: 'pick' },
        pick: { type: 'randomizer', variants: [{ weight: 34, next: 'one' }, { weight: 33, next: 'two' }, { weight: 33, next: 'three' }] },
        one: { type: 'message', blocks: say(ru ? `Привет, ${name}! Всё готово, осталось нажать на кнопку.` : `Hi ${name}! Everything is ready, just tap the button.`, tap('get', ru ? 'Получить' : 'Send it to me', 'gift')) },
        two: { type: 'message', blocks: say(ru ? `${name}, спасибо за комментарий! Прислать сюда?` : `${name}, thanks for the comment! Shall I send it here?`, tap('get', ru ? 'Да, присылай' : 'Yes, please', 'gift')) },
        three: { type: 'message', blocks: say(ru ? `Здорово, что тебе интересно, ${name}! Нажимай, и я отправлю.` : `Glad you like it, ${name}! Tap below and it is yours.`, tap('get', ru ? 'Хочу' : 'I want it', 'gift')) },
        gift: { type: 'message', next: 'end', blocks: say(ru ? 'Держи! Всё по этой ссылке.' : 'Here you go! Everything is behind this link.', link('open', ru ? 'Открыть' : 'Open', 'https://example.com/gift')) },
        end: { type: 'end' },
      }),
    },
  ]
}
