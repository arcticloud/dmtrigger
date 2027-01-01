[![DM Trigger, la alternativa gratuita a ManyChat](../docs/images/hero.webp)](#prueba-la-demo-sin-instagram)

# DM Trigger

[English](../README.md) · [Русская версия](../README.ru.md) · [Escenarios preparados](#dieciséis-escenarios-listos) · [Probar la demo](#prueba-la-demo-sin-instagram) · [Configurar tu cuenta](#configúralo-para-tu-cuenta)

Alguien comenta «guía» en una de tus publicaciones y, un segundo después, recibe la guía por mensaje privado. DM Trigger automatiza este proceso en tu cuenta de Instagram y funciona en tu propio servidor. Utiliza la API oficial de Instagram de Meta.

Es una alternativa gratuita y de código abierto a servicios como ManyChat. No pagas por cada contacto y tanto los contactos como las conversaciones se almacenan en una base de datos de tu propio servidor.

![Un comentario en una publicación, la respuesta por mensaje privado y la ficha del contacto](../docs/images/how.webp)

## Dónde responde

| Plataforma | Qué permite hacer | Cómo conectarla |
|---|---|---|
| **Instagram** | Comentarios, historias, directos y mensajes privados | [Guía](../docs/meta-setup.md) |
| **Telegram** | Un chat privado con tu bot, que también puede comprobar si la persona sigue tu canal | [Guía](../docs/channels/telegram.md) |
| **Messenger** | Comentarios en las publicaciones de tu página de Facebook y sus mensajes | [Guía](../docs/channels/messenger.md) |
| **WhatsApp** | Mensajes a tu número de empresa mediante la API oficial de Cloud | [Guía](../docs/channels/whatsapp.md) |
| **Tu página web** | Una pequeña ventana de chat que puedes añadir con una sola línea | [Guía](../docs/channels/web.md) |

Los escenarios, la bandeja de entrada y el panel son los mismos en todas las plataformas, y puedes gestionar varias cuentas desde un mismo panel. También hay documentación para TikTok, VK y MAX, aunque todavía no se han probado en cuentas reales: [TikTok](../docs/channels/tiktok.md), [VK](../docs/channels/vk.md), [MAX](../docs/channels/max.md).

## Dieciséis escenarios listos

No tienes que crear una conversación desde cero. Elige un escenario, escribe tus propias palabras clave y enlaces, y revisa la conversación completa antes de activarla. Cuando alguien escribe tu palabra clave, el bot elige uno de entre veinte saludos diferentes para que mil personas no reciban exactamente el mismo mensaje.

![Cuatro escenarios: una guía, un precio, un código promocional y un cuestionario](../docs/images/scenes.webp)

![Los dieciséis escenarios y sus palabras clave](../docs/images/all.webp)

<details>
<summary><b>Qué hace cada escenario</b></summary>

| Escenario | Qué ocurre |
|---|---|
| **Guía a partir de un comentario** | Alguien comenta una palabra, recibe tu guía y, dos horas después, puedes saber cómo le está yendo con ella. |
| **Regalo para seguidores** | El bot comprueba si la persona te sigue y le entrega el regalo. Si no te sigue, le pide que lo haga y vuelve a comprobarlo. |
| **Cuestionario de dos preguntas** | Dos preguntas rápidas y después una recomendación que encaja con las respuestas. Puedes verlas en la ficha del contacto. |
| **Reserva en una peluquería** | El cliente elige un servicio y una hora, deja su número de teléfono y tú recibes la solicitud. |
| **Consulta de precios** | Responde a preguntas como «¿cuánto cuesta?» en publicaciones y mensajes privados, y detecta quién necesita una respuesta cuanto antes. |
| **Lista de espera con correo electrónico** | Recopila correos antes de un lanzamiento. El bot comprueba que la dirección sea válida y pide corregirla si hay algún error. |
| **Código promocional desde una historia** | Alguien responde a tu historia con una palabra, recibe un código y un recordatorio antes de que caduque. |
| **Reserva de mesa en un restaurante** | El cliente escribe una palabra, el bot pregunta cuántas personas irán, a qué hora y por qué teléfono puede contactar. Después te pasa la solicitud. |
| **Catálogo de tres productos** | Muestra productos en tarjetas con sus precios y ayuda a elegir la talla directamente en el chat. |
| **Lección gratuita y después el curso** | Entrega la primera lección, vuelve a contactar tres horas después y presenta el curso. |
| **Solicitud de asesoramiento** | Hace tres preguntas antes de una llamada. Si el cliente encaja, le muestra tu calendario; si no, le propone un primer paso más sencillo. |
| **Visita a un inmueble** | Envía el plano y el precio, pregunta para qué se quiere el inmueble y permite reservar una visita. |
| **Sorteo para seguidores** | Comprueba si la persona te sigue, la incluye en el sorteo y te prepara una lista de participantes organizada por etiquetas. |
| **Agradecimiento por una mención** | Alguien te menciona en una historia y el bot le agradece la mención con un regalo. |
| **Palabra clave durante un directo** | Los espectadores escriben una palabra durante tu directo y reciben el enlace mientras sigues hablando. |
| **Menú del primer mensaje** | Cuando alguien te escribe por primera vez, ve las opciones en las que puedes ayudarle. Las preguntas personales te llegan directamente a ti. |

</details>

## De un escenario a una prueba en medio minuto

![Elegir un escenario, escribir una palabra, verlo en el panel y probar la conversación](../docs/images/walk.webp)

## Modifica todo con el ratón

Un escenario es una cadena de tarjetas. Cada tarjeta puede enviar textos, imágenes y botones; hacer preguntas y guardar las respuestas; comprobar si alguien te sigue; esperar; dividir a las personas en grupos; añadir etiquetas o llamar a tu propia API. Además, cada tarjeta muestra cuántas personas han llegado hasta ella y cuántas han pulsado el botón.

![El constructor de flujos](../docs/images/builder.webp)

Una conversación puede comenzar cuando alguien comenta en una publicación, un reel o un directo; escribe una palabra por mensaje privado; responde a una historia o te menciona; envía su primer mensaje; accede mediante un enlace etiquetado o un anuncio; utiliza el menú del chat; o cuando tu propio programa realiza una solicitud.

## Entrega un enlace con una sola palabra

Muchas veces no necesitas un escenario completo: alguien escribe una palabra, recibe un mensaje con un botón y después el enlace. Para eso está la página **Words**. Escribes la palabra, los saludos y el enlace, y la activas. En la lista ves cuántas personas empezaron y cuántas recibieron el enlace, y puedes desactivar una palabra sin borrarla.

![La lista de palabras clave y la revisión de un borrador antes de publicarlo](../docs/images/words.webp)

Antes de publicar un cambio en una palabra o en un escenario, el panel te muestra qué será diferente: qué enlaces son nuevos, cuáles desaparecen y cómo queda cada texto antes y después del cambio.

## Pruébalo y después intervén tú mismo

Puedes probar la conversación completa en un teléfono de prueba antes de que nadie la vea. Cuando empiecen a escribirte personas reales, todas aparecerán en una misma bandeja de entrada. En cuanto respondas a alguien, la automatización se pausa para esa persona. También puedes iniciar conversaciones tú mismo mediante envíos masivos y secuencias de mensajes.

DM Trigger solo envía mensajes a las personas a las que Instagram permite escribir y deja de hacerlo cuando alguien pide que no le contacten más.

![La bandeja de entrada y el teléfono de prueba](../docs/images/panel.webp)

El panel está disponible en inglés y ruso, tiene modo oscuro y claro y también se puede abrir desde un teléfono. Los flujos de conversación se editan desde un ordenador.

## Varias cuentas y un equipo

Si tienes más de una cuenta o alguien te ayuda con los mensajes, cada persona puede entrar con su propio correo electrónico. Recibe un código por correo y solo ve las cuentas que le has abierto. En cada cuenta decides qué puede hacer: todo, modificar los flujos, solo responder a la gente o solo mirar.

![La bandeja de entrada de una cuenta y la lista de cuentas de una persona](../docs/images/accounts.webp)

Cada cuenta funciona por separado y tiene su propia base de datos, así que, si una se detiene, las demás siguen respondiendo. En los ajustes puedes ver quién ha cambiado cada cosa. Para activarlo necesitas un dominio y un servicio que envíe los correos: [la guía](../docs/profile.md), en inglés, explica todos los pasos. Si solo tienes una cuenta, puedes saltarte esta parte y usar una clave de acceso.

## Pídele a tu agente de IA que lo cree

DM Trigger tiene su propio servidor MCP, incluido en la versión gratuita. Claude Code, Codex y otros agentes pueden utilizarlo para crear escenarios por ti.

![Una petición al agente, el borrador que ha creado y el escenario publicado](../docs/images/agent.webp)

Crea una clave en los ajustes del panel. Con el tipo «AI agent» (agente de IA), el agente solo prepara borradores y tú los publicas en el panel. Con «Change flows and broadcasts» (modificar flujos y envíos), también puede publicarlos cuando das tu aprobación. Guarda la clave en un archivo y conecta tu agente:

```sh
claude mcp add dmtrigger -- dmtrigger mcp --token-file ~/.dmtrigger-token   # Claude Code
codex mcp add dmtrigger -- dmtrigger mcp --token-file ~/.dmtrigger-token    # Codex
agy mcp add dmtrigger -- dmtrigger mcp --token-file ~/.dmtrigger-token      # Antigravity
```

Después, puedes escribirle como si hablaras con una persona: «Envía mi guía de primavera cuando alguien escriba primavera; aquí tienes el enlace». El agente prepara un borrador y te muestra la conversación que verá la gente. No tiene herramientas para leer tus contactos ni tus conversaciones. El proceso de trabajo está explicado en [skills/dm-funnels](../skills/dm-funnels/SKILL.md).

Si el bot está en un servidor, el agente puede conectarse directamente a la dirección de tu panel, sin instalar nada en tu ordenador. Con una sola conexión llega a todas tus cuentas: [cómo conectar un agente](../docs/agents.md).

## Prueba la demo sin Instagram

La demo llena el panel con una semana ficticia de comentarios y conversaciones. No necesitas ninguna cuenta y no se envía ningún mensaje.

Con la imagen ya preparada:

```sh
docker run --rm -p 127.0.0.1:8702:8702 ghcr.io/arcticloud/dmtrigger:1.1 demo --host 0.0.0.0 --static /app/webui/dist
```

O puedes construirla tú mismo:

```sh
git clone https://github.com/arcticloud/dmtrigger.git
cd dmtrigger
docker build --tag dmtrigger .
docker run --rm -p 127.0.0.1:8702:8702 dmtrigger demo --host 0.0.0.0 --static /app/webui/dist
```

El comando mostrará un enlace con una clave. Ábrelo en el navegador.

Si no utilizas Docker, necesitarás Python 3.12 o superior y Node.js 20 o superior:

```sh
python -m pip install .
npm --prefix webui ci && npm --prefix webui run build
dmtrigger demo
```

## Configúralo para tu cuenta

Necesitas una cuenta profesional de Instagram, un servidor con Docker y un dominio con HTTPS. También tendrás que crear tu propia aplicación en el panel de Meta. Si se trata de una cuenta tuya, Meta no te pide pasar por la revisión de aplicaciones (App Review).

```sh
docker compose run --rm init          # hace algunas preguntas y crea account.toml y credentials/
docker compose up -d --build
docker compose exec dmtrigger dmtrigger --socket /run/dmtrigger/admin.sock token create owner --scope admin
```

Después, abre `http://127.0.0.1:8702`, introduce la clave y conecta Instagram desde los ajustes.

En [la guía de configuración](../docs/meta-setup.md) encontrarás todos los pasos explicados, incluidos los botones que debes pulsar en el panel de Meta. No expongas el puerto 8702 a Internet: el panel está pensado únicamente para ti.

Si prefieres que alguien se encargue de la instalación, puedes escribir a [nikpopovai@proton.me](mailto:nikpopovai@proton.me) o [solicitar el servicio](../../../issues/new?template=setup.yml).

La instalación cuesta 299 dólares. El programa sigue siendo gratuito.

## Actualiza desde la versión 1.0

En la carpeta donde instalaste el bot, detenlo y copia la base de datos; después descarga el código nuevo y vuelve a construirlo. La copia contiene conversaciones privadas, así que guárdala en un lugar seguro:

```sh
docker compose stop
docker compose cp dmtrigger:/var/lib/dmtrigger ./backup-1.0
git pull
docker compose up -d --build
```

Al arrancar, el bot añade a la base de datos lo que falta. Tus flujos, palabras y contactos se conservan.

## Lo que otras personas ven de DM Trigger

El primer mensaje que alguien recibe de tu bot termina con la frase «Answered by DM Trigger» (Respondido por DM Trigger). Cada persona la ve una sola vez y no incluye ningún enlace. Así es como otras personas descubren este programa gratuito.

Para desactivarla, establece `signature = false` en `account.toml` y reinicia el bot.

## Antes de confiar plenamente en él

Esta es la versión 1.1. Las respuestas a comentarios con palabras clave, los botones y los enlaces ya se han probado en cuentas reales. Nosotros mismos usamos la página Words, varias cuentas y el acceso por correo electrónico desde finales de diciembre de 2026. El constructor visual, los envíos masivos, las secuencias, el menú del chat y el inicio de sesión desde el panel están cubiertos por pruebas automatizadas, pero son funciones nuevas. Prueba un flujo en una segunda cuenta antes de anunciarlo a tu audiencia.

DM Trigger respeta los límites de Meta: solo permite una respuesta privada por comentario y únicamente envía mensajes durante las 24 horas posteriores a que la persona haya escrito o pulsado un botón. Si el programa se interrumpe mientras está enviando un mensaje, no vuelve a enviarlo, por lo que nadie lo recibe dos veces.

Telegram, Messenger, WhatsApp y el chat de la página web se probaron en directo en diciembre de 2026. Las respuestas mediante IA y los pagos en el chat solo están cubiertos por pruebas automatizadas.

## Documentación

- [Conectar tu cuenta de Instagram](../docs/meta-setup.md) o [cualquier otra plataforma](../docs/channels.md).
- [Varias cuentas y acceso por correo electrónico](../docs/profile.md).
- [Conectar un agente de IA](../docs/agents.md).
- [Respuestas mediante IA](../docs/ai-answers.md) y [pagos en el chat](../docs/payments.md).
- [Revisión de aplicaciones de Meta (App Review)](../docs/app-review.md), si conectas cuentas de otras personas.
- [Formato de los flujos](../docs/flow-schema.md) y [API](../docs/openapi.yaml).
- [Cómo funciona la API de Meta](../docs/meta-protocol.md).
- [Qué datos se almacenan y cómo eliminarlos](../PRIVACY.md).
- [Seguridad y cómo informar de un problema](../SECURITY.md).
- [Cómo contribuir al proyecto](../CONTRIBUTING.md).

## Licencia

[GNU AGPL-3.0](../LICENSE). Puedes utilizar, estudiar y modificar DM Trigger, así como vender servicios basados en él. Si otras personas utilizan tu versión modificada a través de una red, debes ofrecerles su código fuente. Si esto no encaja con tu producto, puedes preguntar por una licencia comercial en [nikpopovai@proton.me](mailto:nikpopovai@proton.me).

Los escenarios preparados y las instrucciones para el agente están publicados bajo la licencia MIT, por lo que puedes utilizarlos donde quieras.

DM Trigger no está desarrollado por Meta, Instagram ni ManyChat, ni está afiliado a estas empresas ni cuenta con su respaldo. Sus nombres pertenecen a sus respectivos propietarios.

Las personas que aparecen en las imágenes son generadas por ordenador; no son clientes reales.
