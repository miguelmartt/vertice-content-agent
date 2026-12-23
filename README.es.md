# vertice-content-agent

[![CI](https://github.com/miguelmartt/vertice-content-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/miguelmartt/vertice-content-agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/miguelmartt/vertice-content-agent)](https://github.com/miguelmartt/vertice-content-agent/releases)
[![Licencia: MIT](https://img.shields.io/badge/licencia-MIT-blue.svg)](LICENSE)

[Read in English](README.md)

Agente de contenido para tu blog. Vive en tu VPS como servicio de systemd, investiga qué busca la gente, redacta artículos con Claude Code y te pide permiso por Telegram antes de publicar nada.

Sirve para blogs que están en un repositorio de GitHub: artículos en Markdown (Astro, Hugo, Jekyll y similares) o una web Laravel con un registro PHP y vistas Blade. Lo hice para el blog de [VérticeDev](https://verticedev.es), donde funciona desde octubre de 2026. El bot, los prompts y los artículos que escribe están en castellano.

- **Investiga** cada lunes qué se busca: 90 días de consultas reales de Search Console, el autocompletado de Google, qué páginas pierden impresiones, cuáles salen arriba y nadie abre, y cuáles no tiene indexadas Google.
- **Propone** tres temas por semana: mejoras de artículos que ya tienen impresiones y artículos nuevos con demanda y relación con un servicio. Cada propuesta lleva sus cifras y un ángulo que solo tú puedes dar. También puedes pedirle un tema tuyo con `/tema`.
- **Redacta** con Claude Code y tu suscripción, no con la API. Valida el borrador, lo escribe en el formato de tu web y abre un PR. Te llega una vista previa para leer en el móvil y la lista de lo que conviene revisar.
- **Publica** cuando pulsas «Publicar»: rehace la rama sobre el `main` actual, espera a que la CI esté en verde y fusiona. Si corriges el PR a mano, publica tu versión. El despliegue lo sigues lanzando tú.
- **Aprende** midiendo cada artículo a los 14, 28 y 56 días en Search Console y de lo que apruebas, descartas y comentas.
- **Revisa tus servicios** el día 1 de cada mes: qué servicios tienen búsquedas, cuáles no y qué demanda no cubre ninguno.

Solo librería estándar de Python (3.9 o superior), SQLite y long polling de Telegram: sin dependencias y sin puertos abiertos.

## Pruébalo en un minuto

Hacen falta Python 3.9 o superior y git. Ni tokens ni red:

```bash
git clone https://github.com/miguelmartt/vertice-content-agent.git
cd vertice-content-agent
python -m vca demo
```

O en una línea con [uv](https://docs.astral.sh/uv/): `uvx --from git+https://github.com/miguelmartt/vertice-content-agent vca demo`.

Ejecuta el agente de verdad durante un ciclo completo sobre un blog en Markdown de usar y tirar, con Telegram, Search Console, GitHub y Claude simulados, y enseña todos los mensajes que recibirías: plan, borrador, PR, fusión, producción y medición. Así llega una propuesta:

```
│ Artículo nuevo · Sistemas
│ Copias de seguridad en un VPS: qué copiar y cada cuánto
│ 🎯 copias de seguridad vps · intención informativa
│ 📊 GSC 90 días: 310 impr. · 2 clics · pos. 14,2 · autocompletado: 3 veces
│ 💡 La rutina real con la que Vigía comprueba las copias cada noche
│ 🧩 Qué hay que copiar; Cada cuánto; Dónde guardarlas; Cómo comprobar que sirven
│ Por qué: 310 impresiones en posición 14 y ningún artículo que responda.
│ [✍️ Redactar]  [💬 Ajustar]
│ [🗑 Descartar]
```

## Cómo funciona

```
lunes 08:00 ─ investigar ─ Search Console + autocompletado + indexación → candidatas puntuadas
             └ planificar ─ Claude elige 3 temas con datos → Telegram [Redactar] [Ajustar] [Descartar]
Redactar ─── Claude escribe bloques (no HTML) → validación → formato de tu web → PR → Telegram
             [Publicar] [Pedir cambios] [Descartar]
Publicar ─── rama sobre main con la fecha de hoy → CI en verde → merge del commit revisado
cada 15 min ─ ¿ya está en producción? ¿has fusionado o cerrado el PR a mano?
cada día ─── mide a los 14, 28 y 56 días → ajusta los pesos; recordatorios; copia de seguridad
día 1 ────── informe de servicios + memoria de aprendizajes
```

Los trabajos esperan en una cola guardada en disco. Si el servidor se reinicia a mitad de un borrador, el agente lo retoma; si falla la red, Telegram, GitHub o Claude, lo reintenta cada vez con más pausa y te avisa una sola vez.

### Qué es «aprender» aquí

No se entrena ningún modelo. Hay un bucle de mejora con tres piezas:

1. **Puntuación con pesos.** Cada palabra clave tiene señales entre 0 y 1: impresiones, oportunidad de posición, demanda en el autocompletado, encaje con un servicio, si ya hay un artículo que la cubre, páginas que caen, pocos clics para su posición e intención (comercial, comparación, local). La puntuación es la suma ponderada.
2. **Ajuste por resultados.** A los 28 y 56 días de publicar, el agente compara lo que predijo con lo que midió en Search Console y corrige los pesos por descenso de gradiente: las señales que acertaron ganan peso. Con poco tráfico, los primeros ajustes útiles llegan a los dos o tres meses.
3. **Tus decisiones.** Lo que apruebas y descartas por categoría, intención y tipo multiplica la puntuación. Los motivos de descarte y tus comentarios a los borradores entran en una memoria mensual que resume Claude y que se usa al planificar.

Un tema que descartaste o dejaste caducar, o un artículo que ha cambiado hace poco, no vuelve a salir en cuatro semanas (`VCA_COOLDOWN_DAYS`).

### Qué no hace

- No publica nada sin tu botón.
- No despliega ni toca la carpeta de la web en producción: trabaja en su propio clon.
- No cambia tus servicios: solo te los comenta en el informe mensual.
- Tiene orden de no inventar cifras ni experiencias: lo que necesita de ti lo pregunta en el borrador («Necesito que me confirmes»). Lee el borrador de todas formas.

## Tu web

Pon en `VCA_SITE_TYPE` el formato que usas:

| `VCA_SITE_TYPE` | Archivos de los artículos | URL de un artículo |
|---|---|---|
| `astro` | `src/content/blog/{slug}.md` | `/blog/{slug}/` |
| `hugo` | `content/posts/{slug}.md` | `/posts/{slug}/` |
| `jekyll` | `_posts/{date}-{slug}.md` | `/{categories}/{year}/{month}/{day}/{slug}.html` |
| `markdown` (Eleventy, Next…) | `content/blog/{slug}.md` | `/blog/{slug}/` |
| `laravel` (por defecto) | `app/Support/Blog.php` y `resources/views/blog/{slug}.blade.php` | `/blog/{slug}` |

Astro, Hugo, Jekyll y Eleventy están probados construyendo webs de verdad (Astro 7.4, Hugo 0.172, Jekyll 4.4 y Eleventy 3.1). Next, no.

Si tu web en Markdown no sigue esos valores:

| Variable | Qué cambia | Ejemplo |
|---|---|---|
| `VCA_CONTENT_DIR` | Carpeta de los artículos, con sus subcarpetas | `src/content/articulos` |
| `VCA_CONTENT_FILE` | Nombre de archivo de los artículos nuevos | `{slug}/index.md` |
| `VCA_POST_URL` | Patrón de URL: `{slug}`, `{date}`, `{year}`, `{month}`, `{day}`, `{category}` o `{categories}` (todas, como las escribe Jekyll) | `/articulos/{slug}/` |
| `VCA_FRONT_MATTER` | Clave del front matter de cada campo: `title`, `description`, `date`, `modified`, `category`, `excerpt`, `keywords` | `date=fecha,category=tags` |
| `VCA_FRONT_MATTER_EXTRA` | Claves fijas de los artículos nuevos, en JSON | `{"author": "Ana"}` |
| `VCA_CATEGORIES` | Categorías permitidas. Por defecto, las que ya usan tus artículos | `Negocio,DevOps` |

Lee front matter en YAML y en TOML y conserva las claves y los comentarios que no conoce. Al mejorar un artículo, lo que no sabe escribir se queda como estaba: imágenes, elementos incrustados, componentes, shortcodes, diagramas, avisos, bloques de fórmulas y código con título o líneas marcadas. Si el texto lleva algo que se rompería al reescribirlo, como notas al pie, HTML o fórmulas entre las palabras, listas de tareas o expresiones de plantilla, no mejora ese artículo. Si se lo pides, te dice por qué.

El resto se vuelve a escribir en Markdown sencillo, así que un artículo mejorado pierde las cursivas, las líneas separadoras y la alineación de las tablas, y las listas anidadas quedan en un solo nivel. En Jekyll, el código que lleve una tubería dentro de una tabla pasa a texto normal. Lo ves en el PR antes de publicar.

Las webs en Markdown no tienen una lista de servicios, así que descríbelos en un archivo `vca.json` en la raíz del repositorio de la web. Es opcional, pero el plan y el informe mensual mejoran mucho con él:

```json
{
  "services": [
    {"slug": "copias", "name": "Copias de seguridad", "description": "Copias externas para equipos pequeños", "url": "/servicios/copias/"}
  ],
  "projects": [
    {"slug": "acme", "name": "Acme", "description": "Control de stock para un restaurante", "url": "/proyectos/acme/"}
  ]
}
```

Una web Laravel tiene que guardar el blog como la de VérticeDev: un método privado `posts()` y una constante `CATEGORIES` en `app/Support/Blog.php`, los registros `Services` y `Portfolio` junto a él y una vista por artículo que extiende `layouts.article`.

Conviene que la CI construya la web en cada PR, para que un artículo roto no llegue a `main`. Si la tuya no tiene CI, pon `VCA_REQUIRE_CI=0`.

Para cualquier otra estructura se puede escribir un adaptador: lo explica [CONTRIBUTING.md](CONTRIBUTING.md).

## Puesta en marcha

### 1. En tu ordenador

1. **Bot de Telegram.** Créalo con @BotFather y guarda el token. Mándale `/setjoingroups` a @BotFather y elige *Disable*: el bot solo habla contigo. Escríbele a tu bot en privado y saca tu id de `https://api.telegram.org/bot<TOKEN>/getUpdates` (`message.chat.id`).
2. **Claude Code.** `claude setup-token` genera un token de larga duración de tu suscripción: es `CLAUDE_CODE_OAUTH_TOKEN`.
3. **Search Console.** Crea en Google Cloud un cliente OAuth de tipo «Aplicación de escritorio», con la API de Search Console activada y el estado de publicación en «En producción» (en «Prueba», el token caduca a los 7 días). Después:

   ```bash
   python -m vca gsc-auth --client-secrets ruta/al/cliente.json
   ```

   Inicia sesión con la cuenta propietaria. Te imprime las tres variables `VCA_GSC_*`, con permiso de solo lectura.
4. **GitHub.** Crea un token fine-grained solo para el repositorio de tu web, con Contents y Pull requests en lectura y escritura, y Actions, Commit statuses y Metadata en lectura. Ponle fecha de caducidad: el agente te avisa dos semanas antes. Los tokens fine-grained no admiten Checks, así que el agente lee la CI a través de Actions.

### 2. En el VPS (como root)

```bash
git clone https://github.com/miguelmartt/vertice-content-agent.git /root/vertice-content-agent
bash /root/vertice-content-agent/deploy/install.sh
runuser -u vca -- env HOME=/var/lib/vertice-content-agent bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
nano /etc/vertice-content-agent/env      # tus datos, los tokens y VCA_SITE_TYPE
bash /root/vertice-content-agent/deploy/install.sh   # comprueba todo y arranca
vca check --claude                       # opcional: una llamada real a Claude
journalctl -u vertice-content-agent -f
```

El instalador crea el usuario de sistema `vca`, copia el código a `/opt/vertice-content-agent`, guarda el estado en `/var/lib/vertice-content-agent` (SQLite y su clon de la web) y deja el servicio aislado. No arranca hasta que `vca check` pasa. Si después cambias la configuración, lanza `systemctl restart vertice-content-agent`: si falta algo, el servicio se para y el registro dice qué. Está probado en AlmaLinux 9; debería servir cualquier distribución con systemd y Python 3.9 o superior.

Para probar sin abrir PR, pon `VCA_DRY_RUN=1`: Telegram funciona, pero no sube ramas.

### Actualizar

```bash
git -C /root/vertice-content-agent pull
bash /root/vertice-content-agent/deploy/install.sh
```

La base de datos se migra en el primer arranque, después de guardar una copia en `/var/lib/vertice-content-agent/backups`. Las notas de cada versión están en el [changelog](CHANGELOG.md).

Claude Code no se actualiza solo aquí, porque el servicio no puede escribir en su propio binario. Para actualizarlo, vuelve a ejecutar su instalador (la línea de `runuser` de arriba) y después `vca check --claude`.

### Copias de seguridad

Cada día el agente guarda una copia de su base de datos en `/var/lib/vertice-content-agent/backups` y conserva las 7 últimas (`VCA_BACKUPS`). `vca backup` hace una ahora. Para restaurar una:

```bash
systemctl stop vertice-content-agent
cd /var/lib/vertice-content-agent
rm -f vca.sqlite3-wal vca.sqlite3-shm
install -o vca -g vca -m 0600 backups/vca-2027-01-15.sqlite3 vca.sqlite3
systemctl start vertice-content-agent
```

## Comandos de Telegram

| Comando | Qué hace |
|---|---|
| `/plan` | Propuestas y borradores abiertos, con sus botones |
| `/tema <idea>` | Propone un tema tuyo: busca datos y te manda la propuesta |
| `/investigar` | Investigación y plan ahora |
| `/estado` | Qué está haciendo y qué tiene pendiente |
| `/aprendizaje` | Pesos, preferencias y memoria |
| `/informe` | Informe de servicios ahora |
| `/cancelar` | Olvida la respuesta que estaba esperando |
| `/ayuda` | Cómo funciona |

## Línea de órdenes

En el VPS, el instalador deja el atajo `vca`, que ejecuta como el usuario del servicio y con su configuración:

```bash
vca check            # configuración y conexiones (--claude: también una llamada real)
vca status           # estado y pesos
vca research         # candidatas en consola, sin Claude ni Telegram
vca plan             # plan ahora
vca learn            # mediciones, recordatorios y copia de seguridad ahora
vca report           # informe de servicios ahora
vca backup           # copia de la base de datos, también con el servicio en marcha
```

Si el servicio está en marcha, `plan`, `learn` y `report` se los deja a él. En tu ordenador, usa `python -m vca --env-file mi.env <orden>` desde la carpeta del repositorio.

## Ajustes

Las variables obligatorias están en [`.env.example`](.env.example). Estas son opcionales:

| Variable | Por defecto | Qué hace |
|---|---|---|
| `VCA_PROPOSALS_PER_WEEK` | `3` | Temas del plan semanal |
| `VCA_PLAN_SCHEDULE` | `mon 08:00` | Cuándo planifica |
| `VCA_LEARN_SCHEDULE` | `07:30` | Cuándo mide, recuerda y hace la copia |
| `VCA_REPORT_SCHEDULE` | `1 09:00` | Cuándo manda el informe mensual |
| `VCA_SEEDS` | – | Temas de más para el autocompletado, separados por comas |
| `VCA_LOCAL_AREAS` | – | Sitios en los que trabajas. Solo las búsquedas que los nombran cuentan como locales |
| `VCA_COOLDOWN_DAYS` | `28` | Días que espera antes de repetir un tema descartado o caducado, o un artículo que ha cambiado hace poco |
| `VCA_REMIND_DAYS` | `3` | Días que espera antes de recordarte lo que tienes pendiente. Con `0` no lo hace |
| `VCA_MIN_WORDS` | `900` | Longitud mínima de un borrador |
| `VCA_MODEL_PLAN`, `VCA_MODEL_DRAFT` | `sonnet` | Modelo de Claude para planificar y para redactar |
| `VCA_LLM_MAX_CALLS_PER_DAY` | `20` | Tope diario de llamadas a Claude |
| `VCA_MERGE_METHOD` | `merge` | `merge`, `squash` o `rebase` |
| `VCA_REQUIRE_CI` | `1` | Con `0` fusiona sin CI si el repositorio no tiene |
| `VCA_BACKUPS` | `7` | Copias diarias que conserva. Con `0` no las hace |

## Seguridad

El agente trata como no fiable todo lo que escribe la IA y todo lo que lee de Google: un texto puede intentar colarse en el artículo. Por eso:

- **La IA no escribe HTML ni Blade.** Devuelve bloques, con negritas, código y enlaces como único formato del texto, y el agente los convierte al de tu web. Todo lo que un motor de plantillas, MDX o un shortcode podría interpretar se guarda como entidad HTML. El lector ve lo mismo. Al final, una comprobación rechaza el borrador si queda algo de esa sintaxis en el texto.
- **Claude no tiene herramientas**: sin acceso a archivos, a la red ni a comandos, en una carpeta vacía y solo con su token.
- **Cada proceso recibe lo mínimo.** PHP no ve ningún token y git solo recibe el de GitHub, que necesita para subir la rama. Claude no recibe nunca una clave de API, así que siempre usa tu suscripción.
- **Solo tú** puedes usar el bot: tu usuario, en tu chat privado con él.
- **Nada se fusiona sin ti.** Cada botón «Publicar» va ligado a su borrador, y la fusión solo se hace sobre el commit cuya CI ha pasado.
- **Servicio aislado con systemd**: solo escribe en su carpeta de estado, no puede ejecutar nada de ella salvo Claude Code y no puede modificar ese binario.

Modelo de amenazas completo y cómo informar de un fallo: [SECURITY.md](SECURITY.md) (en inglés).

## Límites conocidos

- La interfaz, los prompts y los artículos están en castellano. Para otro idioma hay que traducir `vca/prompts/` y los textos del bot.
- El autocompletado de Google no tiene API oficial: da señales de demanda, no volúmenes. El agente pide como mucho 300 consultas por semana, con pausas, y si Google le frena (429) lo deja hasta la semana siguiente.
- Claude Code gasta del cupo de tu suscripción. Un plan semanal y un borrador son unas 2 o 3 llamadas. Si llegas al límite, el agente espera y lo reintenta.
- Con poco tráfico, el aprendizaje por resultados es lento. Hasta tener datos, mandan las señales por defecto y tus decisiones.
- No puede pedir la indexación por ti: Google no tiene una API para eso. Te avisa cuando una página lo necesita.

## Desarrollo

```bash
python -m unittest discover -s tests -t .
```

Los tests no necesitan red ni tokens: recorren el agente entero con dobles, y git y el cliente HTTP con repositorios y servidores locales. [CONTRIBUTING.md](CONTRIBUTING.md) tiene un mapa del código y explica cómo añadir un formato de web.

## Licencia

[MIT](LICENSE) © 2026 VerticeDev
