# Bot de chollos de Amazon → Telegram (paso a paso)

Qué hace: vigila las categorías que te interesan (hogar, tecnología, moda, juguetes, bricolaje, informática,
videojuegos, iluminación, cuidado personal, deporte, coche y moto...) y busca productos **nuevos** de amazon.es que:
- tengan una bajada de **35 % o más** sobre su precio real de los últimos meses, sin variaciones de precio raras,
- se vendan mucho (compras del último mes, ranking, tendencia y listas de más vendidos),
- sean productos con marca, buenas reseñas y vendidos por Amazon o por un vendedor fiable.

Publica en Telegram de 10:00 a 00:00 (hora de Madrid), con al menos 1 hora entre posts, solo si hay algo bueno.
Si no hay nada que cumpla, no publica nada. No hay mínimo de posts al día (máximo 10 por seguridad).

Productos usados: de momento no se publican, solo nuevos.

IMPORTANTE: arranca en **modo prueba**. No publica nada hasta que tú lo actives (paso 7).
Nota: lo he probado con datos de ejemplo, pero no he podido conectarme a Keepa desde aquí.
Por eso el modo prueba: si algo falla en la primera ejecución, me pegas el texto del registro y lo arreglo.

## Paso 1 · Cuentas que necesitas
| Qué | Para qué | Coste |
|---|---|---|
| **GitHub** (github.com) | ejecutar el programa solo | gratis |
| **Amazon Asociados** (afiliados.amazon.es) | tu identificador de afiliado (algo como `tunombre-21`) | gratis |
| **Keepa** (keepa.com → API) | historial real de precios | de pago mensual, mira el plan más barato |
| **Telegram** | donde se publican los posts | gratis |
| **Anthropic API** (console.anthropic.com) *opcional* | redactar frases más naturales. Es independiente de tu suscripción a Claude. Sin ella, el bot usa una plantilla fija | céntimos al mes |

## Paso 2 · Telegram
1. En Telegram busca **@BotFather**, escribe `/newbot` y sigue las instrucciones. Te dará un **token** (texto largo). Guárdalo.
2. Crea un **canal** (Nuevo canal → público) y ponle un nombre de enlace, p. ej. `@mis_chollos`.
3. En el canal: Administradores → Añadir administrador → busca tu bot y dale permiso para publicar.
4. Tu "chat" es el nombre del canal con arroba: `@mis_chollos`.

## Paso 3 · Amazon Asociados
En Asociados, en la configuración de tu cuenta, añade tu canal de Telegram a la lista de sitios web/apps (Amazon lo exige para poder poner enlaces ahí).
Tu **identificador** es el que acaba en `-21`.

## Paso 4 · Crear el repositorio en GitHub
1. En GitHub: botón **+** → **New repository**. Nombre: `chollos-amazon`. Márcalo **Public** (así no tienes límite de minutos). Create.
2. **Add file → Upload files** y sube `chollos.py` y `README.md`.
3. **Add file → Create new file**. En el nombre escribe exactamente: `.github/workflows/chollos.yml`
   (al escribir las barras se crean las carpetas solas). Pega dentro todo el contenido del archivo `chollos.yml` y pulsa **Commit changes**.

## Paso 5 · Guardar tus claves de forma segura
En el repositorio: **Settings → Secrets and variables → Actions → New repository secret**. Crea estos (nombre exacto y su valor):

| Nombre | Valor |
|---|---|
| `KEEPA_KEY` | tu clave de Keepa |
| `AMAZON_TAG` | tu identificador de afiliado (`tunombre-21`) |
| `TELEGRAM_TOKEN` | el token de BotFather |
| `TELEGRAM_CHAT` | `@mis_chollos` |
| `ANTHROPIC_API_KEY` | (opcional) tu clave de Anthropic |

Después: **Settings → Actions → General → Workflow permissions → Read and write permissions → Save.**

## Paso 6 · Probar
1. Pestaña **Actions** → **Chollos Amazon** → **Run workflow** → Run.
2. Cuando termine (1 minuto), entra en la ejecución → **ejecutar** → **Ejecutar bot** y lee el registro.
   Verás cuántos productos se analizaron, cuáles pasaron y por qué se rechazó el resto, y un ejemplo de post.
3. Si sale un error en rojo, cópialo y pégamelo.

## Paso 7 · Activarlo de verdad
Cuando el ejemplo de post te guste: **Settings → Secrets and variables → Actions → pestaña Variables → New repository variable**
Nombre `MODO_PRUEBA`, valor `0`. Desde ese momento publica solo.
Para volver a pruebas, bórrala o ponla en `1`.

## Ajustes
Todo está al principio de `chollos.py` (descuento mínimo, precio mínimo, posts máximos al día, horario…).
Para cambiarlo, abre el archivo en GitHub, pulsa el lápiz, edita y guarda.

## Si deja de ejecutarse
GitHub desactiva las tareas programadas tras 60 días sin actividad. Si pasa, entra en Actions y pulsa "Enable workflow".

## Reglas de Amazon (revísalas)
- Cada post lleva el aviso de afiliado. No lo quites.
- Por defecto el post no muestra el precio exacto, solo el % de bajada, porque Amazon limita cómo mostrarlo fuera de su web.
- Necesitas ventas reales a través de tus enlaces en tus primeros 180 días para que no te cierren la cuenta de Asociados.
