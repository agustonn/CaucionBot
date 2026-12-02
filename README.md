# CaucionBot

Bot que vigila la tasa de caución en pesos durante el día y, si al cierre se
"dispara" por una suba en la demanda de pesos, coloca tus pesos a 1 día
automáticamente. Opera punta a punta en **PPI (Portfolio Personal Inversiones)**
con su API oficial.

## Por qué funciona la idea

La caución a 1 día suele saltar en los últimos minutos de la rueda: bancos y
ALyCs que quedaron cortos de pesos salen a tomar a cualquier tasa para cerrar su
posición. Pasa más seguido en fin de mes (encajes), fechas de vencimientos de
impuestos, aguinaldo y licitaciones del Tesoro. El que tiene pesos líquidos en
ese momento cobra esa tasa por un día (o tres, si es viernes).

## Dónde se puede automatizar

| Broker | API | ¿Opera cauciones por API? | Veredicto |
|---|---|---|---|
| **PPI** | Oficial, documentada, con sandbox | **Sí**: operación `COLOCAR-CAUCION`, tipo `CAUCIONES` | **Elegido** |
| Cocos Capital | No oficial (librería `pyCocos`, ingeniería inversa de la app) | Sí (`api/v2/orders/caucion`) | Funciona, pero sin soporte, con 2FA y riesgo de que la cambien o de violar términos |
| IOL | Oficial | No: solo Comprar/Vender, FCI y cheques | Solo sirve para alertas (`BROKER=iol`) |
| Interactive Brokers | Oficial | No opera BYMA | No aplica |
| C/C Galicia | Sin API para personas | No | Solo como origen de los fondos |

PPI además expone el calendario de feriados, el saldo disponible por plazo de
liquidación y el estado de cada orden, así que el bot no depende de nada manual
una vez que la plata está en la cuenta.

**Fondeo:** transferí desde Galicia a PPI el monto que quieras tener trabajando.
Como la caución a 1 día devuelve la plata al día siguiente, queda disponible para
volver a colocar sin tocar el banco.

## Cómo sacar las credenciales de PPI

1. Abrí cuenta en PPI y fondeala (la API pide haber fondeado al menos una vez).
2. En la web: **Gestiones → Gestión de servicio API**, activá el servicio y
   generá tu `ApiKey` y `ApiSecret`. Ahí también están el `AuthorizedClient` y
   el `ClientKey` de producción. Los de sandbox te llegan por mail.
3. Cargalos en `.env` (ver `.env.example`). Empezá con `PPI_SANDBOX=true`.

## Estrategia

Cada día hábil (consulta feriados a PPI), de 11:05 a 16:58:30:

1. Calcula el plazo al próximo día hábil con el calendario de feriados de PPI
   (1 día, 3 los viernes, 6 un jueves antes de un fin de semana largo) y sigue
   ese ticker: `PESOS1`, `PESOS3`, `PESOS6`, etc.
2. Lee el **intradiario** de PPI: un punto por minuto con TNA y volumen en pesos.

### ¿Qué es "se disparó"?

- **Tasa de ahora**: promedio de los últimos 3 minutos ponderado por volumen.
  Una operación suelta y chica a una tasa rara no la mueve.
- **Tasa normal del día**: mediana antes de las 16:15, ponderada por volumen
  (si no hay datos, la de los días anteriores guardados).
- **Se disparó** cuando, durante 2 minutos seguidos:
  1. la tasa de ahora es al menos **1,5 veces la normal** (con 19%, desde 28,5%), y
  2. en esos minutos se operó al menos el volumen típico (hay plata detrás).

| Caso | Resultado |
|---|---|
| 4/11: de 18,9% a 26,1% (1,38x) | No es disparada |
| 5/11: `PESOS6` de 40% a 190% entre 16:50 y 16:59 | Disparada desde las 16:54 |
| Un minuto suelto a 200% con $1M operado | No es disparada |
| 19/11: 19-20% todo el día | No es disparada |

### Qué coloca

- **Durante la disparada**, una orden de `TRAMO_PCT` (20%) del capital del día
  apenas se confirma, y otra cada vez que la tasa supera en `SALTO_TRAMO_PCT`
  (15%) a la orden anterior. Puede colocar muchas veces en el día.
- **A las 16:58:30 coloca todo lo que sobró**, haya o no disparada: mejor rendir
  algo que 0. Como la caución a 1 día vence al día siguiente, esa plata vuelve a
  estar disponible la tarde siguiente.

Con $1.000.000 y la disparada real del 5/11 eso da: $200.000 a ~66,6% (16:54),
$200.000 a ~122% (16:56) y $600.000 a 174,5% (16:58). Promedio de más de 140%.
Un día normal como el 19/11: $1.000.000 a ~19,3% a las 16:58:30. Está en los tests.

### Cada orden en PPI

- pide un **presupuesto** (`Order/Budget`) a tasa límite `TNA - SLIPPAGE_PP`;
- verifica que el presupuesto coincida con el monto pedido (si no, no confirma);
- acepta los disclaimers que devuelve PPI (quedan en el log) y **confirma**
  (`Order/Confirm`) con un `externalID` por día y orden.

Si una orden falla, **no reintenta y no manda más órdenes ese día**: te avisa
para que lo revises (con plata real, reintentar a ciegas puede duplicar). A las
17:02 te avisa el estado de cada orden y guarda el intradiario del día en SQLite
(tabla `intradia`), que sirve de base para los días siguientes y para calibrar.

## Instalación

Solo usa la biblioteca estándar de Python (3.9 o más nuevo). No hace falta el
SDK `ppi-client`: fija `msgpack==1.0.2`, que no instala en Python 3.12+, y el bot
habla REST directo.

```bash
git clone https://github.com/agustonn/CaucionBot.git
```

```bash
cd CaucionBot && cp .env.example .env
```

Completá `.env` y probá:

```bash
python3 -m caucionbot.main probe
```

`probe` muestra la cuenta, el plazo al próximo hábil, las tasas de `PESOS1` a
`PESOS{MAX_DIAS}` y tu saldo en pesos.

```bash
python3 -m caucionbot.main check
```

`check` hace una evaluación puntual sin ejecutar nada.

### Correrlo todos los días

Necesita una máquina prendida durante la rueda (una VPS chica, una Raspberry o
tu PC). Con cron, de lunes a viernes:

```bash
CRON_TZ=America/Argentina/Buenos_Aires
0 11 * * 1-5 cd /ruta/CaucionBot && python3 -m caucionbot.main run >> bot.log 2>&1
```

GitHub Actions no sirve: sus crons se atrasan varios minutos y la disparada dura
pocos minutos.

### Telegram (opcional, recomendado)

1. Hablá con `@BotFather`, creá un bot y copiá el token a `TELEGRAM_TOKEN`.
2. Mandale un mensaje a tu bot y sacá tu chat id de
   `https://api.telegram.org/bot<TOKEN>/getUpdates` para `TELEGRAM_CHAT_ID`.

## Windows (PowerShell)

PowerShell de Windows no acepta `&&`: los comandos van de a uno. En Windows
Python se llama `python` (o `py`), no `python3`. Trabajá en tu carpeta de
usuario, no en `C:\WINDOWS\system32`.

```powershell
cd $HOME
```

```powershell
git clone -b claude/financial-bot-auto-deposits-s0dl6k https://github.com/agustonn/CaucionBot.git
```

```powershell
cd CaucionBot
```

```powershell
Copy-Item .env.example .env
```

```powershell
notepad .env
```

```powershell
python -m caucionbot.main doctor --budget
```

## Implementación paso a paso

### 1. Diagnóstico contra el sandbox

Con las claves de sandbox en `.env` y `PPI_SANDBOX=true`:

```bash
python3 -m caucionbot.main doctor --budget
```

Prueba login, cuentas, feriados, instrumentos de caución, tasas, puntas, saldo
y órdenes activas, y pide un **presupuesto** de caución por `MONTO_MIN`. El
presupuesto no crea ninguna orden: el doctor nunca llama a `Order/Confirm`.
Deja todo en `doctor.txt`, con las claves reemplazadas por `<SECRETO>` y la
cuenta enmascarada. Revisalo y compartilo si hay que ajustar algo (formato de
tickers, unidad de la tasa, estados de orden).

### 2. Un día completo en sandbox

`PPI_SANDBOX=true`, `DRY_RUN=false`, `MODO=auto`, `SOLO_DISPARADA=false`
(así coloca sí o sí a la hora límite y ves el ciclo entero):

```bash
python3 -m caucionbot.main run -v
```

### 3. Producción en simulación (1 o 2 semanas)

Claves de producción, `PPI_SANDBOX=false`, `DRY_RUN=true`. Repetí el `doctor`
(sin `--budget` si preferís) y dejalo correr todos los días: junta historia de
tasas y registra qué habría hecho en la tabla `ordenes` de `caucionbot.sqlite`.
Ajustá `FACTOR_DISPARADA` según cuántas veces disparó.

### Probar una orden real ya mismo

Con la cuenta fondeada y la rueda abierta:

```bash
python -m caucionbot.main orden --monto 100000
```

Coloca **una** caución al plazo del próximo hábil, a la última TNA menos
`SLIPPAGE_PP`, siempre pidiendo confirmación (escribí `s` y Enter, 2 minutos
para responder), y sigue el estado de la orden en PPI durante ~90 segundos.
Ignora `DRY_RUN` y no cuenta como tramo del día. Todo queda en `caucionbot.log`.

### 4. Producción real, confirmando cada orden

Fondeá la cuenta (mínimo AR$100.000 por orden) y poné `DRY_RUN=false`,
`MODO=confirmar` y un `MONTO_MAX` chico. Cuando el bot decide colocar, te
muestra la orden en la consola y espera que escribas `s` y Enter
(`CONFIRMAR_SEG` segundos). Si no respondés, no envía nada y vuelve a preguntar
en la próxima evaluación; si respondés `n`, no envía más tramos ese día.
Cada orden tiene que superar el mínimo de AR$100.000: con poco capital, el bot junta el resto en la última.

### 5. Producción automática

Cuando confíes en lo que hace, `MODO=auto` y subí `MONTO_MAX`.

## Correrlo en la nube, solo, todos los días

Lo más simple y confiable es un servidor Linux chico (una "VPS") prendido todo
el tiempo. El bot arranca solo de lunes a viernes a las 10:58 (hora de Buenos
Aires), se saltea feriados y termina a las 17:02.

1. **Creá el servidor:** Ubuntu 24.04, el plan más chico alcanza (el bot solo
   usa Python y un archivo SQLite). Cualquier proveedor sirve: DigitalOcean,
   Hetzner, Vultr, Google Cloud, Oracle Cloud, etc.
2. **Entrá a su consola.** Casi todos tienen un botón "Console" en la web;
   desde Windows también sirve `ssh root@IP-DEL-SERVIDOR` en PowerShell.
3. **Instalá con un comando:**

```bash
curl -fsSL https://raw.githubusercontent.com/agustonn/CaucionBot/claude/financial-bot-auto-deposits-s0dl6k/deploy/instalar.sh | sudo bash
```

   Instala Python y git, sincroniza el reloj, crea un usuario `caucionbot`,
   baja el código a `/opt/CaucionBot`, crea el `.env` (con `MODO=auto` y
   `DRY_RUN=true`) y programa el arranque diario.

4. **Cargá tus claves** (pegá las 4 de PPI, `PPI_SANDBOX=false`, `MONTO_MAX` y
   Telegram). Guardá con Ctrl+O, Enter y salí con Ctrl+X:

```bash
sudo nano /opt/CaucionBot/.env
```

5. **Probá** que el servidor llega a PPI y a Telegram:

```bash
cd /opt/CaucionBot && sudo -u caucionbot python3 -m caucionbot.main doctor
```

```bash
cd /opt/CaucionBot && sudo -u caucionbot python3 -m caucionbot.main aviso
```

6. Cuando quieras que opere de verdad, `DRY_RUN=false` en el `.env`. No hace
   falta reiniciar nada: lo lee al arrancar cada día.

**Importante:**
- **Un solo bot a la vez.** Si queda corriendo también en tu PC, van a colocar
  los dos.
- **Telegram es tu único aviso** en la nube: configuralo (ver arriba) y probalo
  con `aviso`.
- `MODO=confirmar` necesita consola: en el servidor el bot no arranca con ese
  modo y te avisa. Usá `MODO=auto` (o `MODO=alerta`).

Comandos útiles en el servidor:

```bash
journalctl -u caucionbot -f
```

```bash
systemctl list-timers caucionbot.timer
```

```bash
sudo systemctl start caucionbot
```

El primero muestra el log en vivo, el segundo la próxima corrida y el tercero
la arranca ahora sin esperar a las 10:58. Para actualizar el código, volvé a
correr el instalador: baja la última versión y no toca tu `.env` ni tu historial.

GitHub Actions no sirve para esto: sus horarios se atrasan o se saltean y el
plan gratis no alcanza para 6 horas por día.

En Windows (si preferís tu PC): Programador de tareas, tarea diaria de lunes a
viernes a las 10:58 que ejecute `python -m caucionbot.main run` con la carpeta
del repo como directorio de inicio (y la PC sin suspenderse hasta las 17:02).

## Lo que ya verificamos contra PPI producción

- Las cauciones en pesos son los tickers `PESOS1` a `PESOS120` (número = días).
  `SearchInstrument` solo las devuelve si no se filtra por tipo.
- `MarketData/Current` **no es en vivo** para cauciones: es el cierre del
  último día que operó cada plazo. La tasa en vivo sale de `MarketData/Intraday`:
  un punto por minuto con `price` = TNA en % y `volume` en pesos.
- El plazo que opera es el del próximo hábil según `Configuration/Holidays`:
  el 5/11/2026 operó `PESOS6` (390 puntos en el intradiario).
- La operación es `COLOCAR-CAUCION` sin tilde, aunque la documentación diga
  `COLOCAR-CAUCIÓN`. El bot toma los valores exactos de `Configuration/*`.

## Lo que falta verificar

- Que el intradiario se actualice **durante** la rueda y con cuánto atraso
  (correr `doctor` entre 16:30 y 16:55 y comparar la hora del último punto con
  la hora local).
- La respuesta de `Order/Budget` para una caución (con la cuenta fondeada).
- **Costos:** PPI cobra 2% + IVA anual en la caución colocadora en pesos según
  fuentes de terceros. Confirmalo en el tarifario y ajustá `COSTOS_PP`.
- **Mínimos:** PPI pide AR$100.000 por caución y cantidades enteras.

## Riesgos

La caución colocadora está garantizada por el mercado (BYMA), con riesgo de
contraparte muy bajo pero no nulo. El bot acepta automáticamente los disclaimers
que PPI devuelve en el presupuesto (los registra en el log). Esto no es
asesoramiento financiero.

## Tests

```bash
python3 -m unittest -v
```

Incluyen una simulación de un día completo con un broker falso, y el flujo de
PPI (presupuesto, control de monto y confirmación) contra una API falsa.

## Estructura

- `caucionbot/strategy.py`: parseo y decisión (lógica pura, testeada).
- `caucionbot/ppi.py`: cliente REST de PPI y broker que opera cauciones.
- `caucionbot/iol.py`: IOL como fuente de tasas, solo alertas.
- `caucionbot/store.py`: historial de tasas y órdenes en SQLite.
- `caucionbot/main.py`: loop del día y CLI.
- `caucionbot/notify.py`: avisos por Telegram.
