# Avisador de caídas (core y satélite)

Vigila **MSCI World y oro (core)** y **Nvidia (satélite)** con Twelve Data, de lunes a viernes de 7:31 a 22:59 (hora de Madrid), y te avisa al móvil con **ntfy** cada vez que un activo cae otro 5 % desde su **pico local reciente**. A las 7:31 te manda el aviso de apertura. No compra ni vende nada.

## Cómo funciona el pico local
- Si el precio sube por encima del pico, el pico sube con él.
- Avisa en -5 %, -10 %, -15 %... Cada tramo, una sola vez. Si cruza varios de golpe, solo avisa del más profundo.
- Mientras cae, guarda el suelo. Si desde el suelo rebota un 5 %, la caída termina: el pico pasa a ser ese precio y los tramos se borran.
- Caída = (precio − pico) / pico.
- El primer día reconstruye el pico, el suelo y los tramos ya pasados a partir de los cierres diarios del último año. Así no te llegan avisos de caídas antiguas.

## Fuentes (plan gratis de Twelve Data)
Para cada activo prueba las fuentes de `config.json` por orden y se queda con la primera que funcione:
- MSCI World: EUNL (Xetra) → IWDA (Euronext) → URTH pasado a euros. Con el plan gratis lo normal es que acabe en **URTH en €**: sigue el mismo índice, pero solo cotiza de 15:30 a 22:00.
- Oro: PPFB (Xetra) → **XAU/EUR** (oro en euros, cotiza casi todo el día) → XAU/USD pasado a euros.
- Nvidia: NVDA (en dólares, de 15:30 a 22:00).

## Cupo
El cupo es de 800 créditos al día y deja 25 de margen. Cada ejecución (cada 5 minutos) hace hasta 3 revisiones, siempre que sobre cupo para el resto del día. **El core va primero**: Nvidia solo entra si después queda cupo para el core hasta las 22:59. Si no queda, se salta Nvidia.

## Puesta en marcha
1. Crea un repositorio **público** en GitHub (en uno privado, revisar cada 5 minutos se come los minutos gratis de Actions) y sube estos archivos.
2. En el repositorio, ve a **Settings → Secrets and variables → Actions → New repository secret** y crea estos secretos:
   - `TWELVE_DATA_KEY`: tu clave de Twelve Data.
   - `NTFY_TOPIC`: un nombre largo y difícil de adivinar, por ejemplo `avisador-ivan-8k3p2x`.
   - `CAJA_JSON`: el contenido de `caja.ejemplo.json` con tus datos reales. Va como secreto para que tu saldo no quede a la vista en un repositorio público.
3. En el móvil, instala la app **ntfy** y suscríbete a ese mismo tema.
4. En la pestaña **Actions**, abre "Avisador de caídas" → **Run workflow** y marca "forzar" para probarlo ya.

## Caja de munición
Cuando hagas una compra extra o cambie tu saldo, actualiza el secreto `CAJA_JSON`: añade una línea en `movimientos`, o pon un saldo y una fecha nuevos. Plan escalonado (en % de la caja): -5 %: 10 · -10 %: 15 · -15 %: 20 · -20 %: 25 · -25 %: 30 · desde -30 %, la caja ya estaría gastada. Si caen los dos activos del core a la vez, la cantidad se reparte 80 % MSCI World y 20 % oro. Nvidia usa lo que quede de la caja después del core.
