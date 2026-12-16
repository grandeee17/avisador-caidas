#!/usr/bin/env python3
"""Avisador de caídas de Iván (core y satélite).

- Core: MSCI World y oro. Satélite: Nvidia. El satélite nunca le quita
  consultas al core: si el cupo de Twelve Data no llega, se recorta Nvidia.
- Mide la caída desde el PICO LOCAL RECIENTE (no el máximo histórico):
    * si el precio supera el pico, el pico sube con él;
    * avisa en cada tramo de -5 % (-5, -10, -15...), cada tramo una sola vez;
    * guarda el suelo; si desde el suelo rebota un 5 %, la caída termina:
      el pico pasa a ser el precio actual y los tramos se borran.
- Caídas sobre el precio real: (precio - pico) / pico.
- Aviso de apertura a las 7:31 (hora de Madrid), de lunes a viernes.
- Solo avisa de caídas. No compra ni vende nada.

Variables de entorno (secretos de GitHub):
  TWELVE_DATA_KEY  clave de Twelve Data (obligatoria)
  NTFY_TOPIC       tema de ntfy al que estás suscrito en el móvil (obligatorio)
  CAJA_JSON        datos de tu caja de munición (opcional; si no, caja.json)
Opciones: --forzar (ignora el horario), --sin-avisos (no envía nada).
"""
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

AQUI = os.path.dirname(os.path.abspath(__file__))
RUTA_CONFIG = os.path.join(AQUI, "config.json")
RUTA_ESTADO = os.path.join(AQUI, "estado.json")
RUTA_CAJA = os.path.join(AQUI, "caja.json")
API = "https://api.twelvedata.com"
NY = ZoneInfo("America/New_York")
EPS = 1e-9


# ---------------------------------------------------------------- utilidades
def cargar(ruta, defecto):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return defecto


def guardar(ruta, datos):
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)
        f.write("\n")


def num(x, dec=2):
    """Formato español: 1.234,56"""
    s = f"{x:,.{dec}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fecha_es(iso):
    return datetime.fromisoformat(iso).strftime("%d-%m-%Y")


def hhmm(t):
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def eeuu_abierto(ahora):
    ny = ahora.astimezone(NY)
    if ny.weekday() > 4:
        return False
    m = ny.hour * 60 + ny.minute
    return 9 * 60 + 30 <= m <= 16 * 60


# ------------------------------------------------------------- Twelve Data
class Cupo(Exception):
    pass


class TwelveData:
    def __init__(self, clave, estado, cupo):
        self.clave = clave
        self.estado = estado
        self.cupo = cupo

    def usados(self):
        return self.estado["creditos"]["usados"]

    def quedan(self):
        return self.cupo - self.usados()

    def _get(self, ruta, params, coste):
        if self.usados() + coste > self.cupo:
            raise Cupo("sin cupo")
        params = dict(params, apikey=self.clave)
        url = f"{API}/{ruta}?{urllib.parse.urlencode(params)}"
        self.estado["creditos"]["usados"] += coste
        with urllib.request.urlopen(url, timeout=25) as r:
            datos = json.loads(r.read().decode("utf-8"))
        if isinstance(datos, dict) and datos.get("status") == "error":
            raise ValueError(f"{params.get('symbol')}: {datos.get('code')} {datos.get('message')}")
        return datos

    @staticmethod
    def _p(fuente):
        p = {"symbol": fuente["symbol"]}
        if fuente.get("exchange"):
            p["exchange"] = fuente["exchange"]
        return p

    def precio(self, fuente):
        d = self._get("price", self._p(fuente), 1)
        return float(d["price"])

    def quote(self, fuente):
        return self._get("quote", self._p(fuente), 1)

    def historico(self, fuente, dias):
        p = dict(self._p(fuente), interval="1day", outputsize=min(dias, 5000), order="ASC")
        d = self._get("time_series", p, 1)
        return [(v["datetime"][:10], float(v["close"])) for v in d["values"]]


# ------------------------------------------------------- lógica de picos
def nuevo_estado_activo(precio, fecha):
    return {"pico": precio, "fecha_pico": fecha, "suelo": precio,
            "fecha_suelo": fecha, "tramo_avisado": 0}


def actualizar(est, precio, fecha, tramo_pct, rebote_pct):
    """Aplica un precio. Devuelve el tramo nuevo cruzado (5, 10...) o 0."""
    if precio >= est["pico"]:
        # Sube por encima del pico: el pico sube con él y no hay caída en curso.
        est.update(pico=precio, fecha_pico=fecha, suelo=precio,
                   fecha_suelo=fecha, tramo_avisado=0)
        return 0
    if precio < est["suelo"]:
        est["suelo"], est["fecha_suelo"] = precio, fecha
    caida = (precio - est["pico"]) / est["pico"] * 100  # negativa
    tramo = int(math.floor((-caida + EPS) / tramo_pct)) * tramo_pct
    nuevo = 0
    if tramo >= tramo_pct and tramo > est["tramo_avisado"]:
        est["tramo_avisado"] = tramo  # solo el más profundo, una sola vez
        nuevo = tramo
    rebote = (precio - est["suelo"]) / est["suelo"] * 100
    if rebote + EPS >= rebote_pct:
        # La caída termina: se olvida el pico viejo y se empieza de cero.
        est.update(pico=precio, fecha_pico=fecha, suelo=precio,
                   fecha_suelo=fecha, tramo_avisado=0)
    return nuevo


def arrancar_desde_historico(cierres, tramo_pct, rebote_pct):
    """Reconstruye pico, suelo y tramos ya pasados sin avisar."""
    est = None
    for f, c in cierres:
        if est is None:
            est = nuevo_estado_activo(c, f)
        else:
            actualizar(est, c, f, tramo_pct, rebote_pct)
    return est


# ------------------------------------------------------ caja de munición
def tipo_en(tipos, dia):
    t = 0.0
    for x in sorted(tipos, key=lambda x: x["desde"]):
        if date.fromisoformat(x["desde"]) <= dia:
            t = x["tin"]
    return t


def caja_estimada(caja, hoy):
    if not caja:
        return None
    d = date.fromisoformat(caja["fecha"])
    saldo = float(caja["saldo"])
    compras = float(caja.get("dinero_compras", 0))
    ret = caja.get("retencion_pct", 19) / 100
    ultima = date.fromisoformat(caja["ultima_compra"]) if caja.get("ultima_compra") else None
    semanal = float(caja.get("compra_semanal", 0))
    movs = {}
    for m in caja.get("movimientos", []):
        movs.setdefault(m["fecha"], 0.0)
        movs[m["fecha"]] += float(m["importe"])
    # Movimientos del mismo día del saldo base: se suponen ya incluidos si son anteriores.
    interes_mes = 0.0
    dia = d
    while dia < hoy:
        dia += timedelta(days=1)
        if dia.day == 1:
            saldo += caja.get("ingreso_mensual_caja", 0)
            compras += caja.get("ingreso_mensual_compras", 0)
            saldo += interes_mes * (1 - ret)
            interes_mes = 0.0
        if ultima and semanal and (dia - ultima).days > 0 and (dia - ultima).days % 7 == 0:
            compras -= semanal
            if compras < 0:
                saldo += compras
                compras = 0.0
        saldo += movs.get(dia.isoformat(), 0.0)
        interes_mes += (saldo + compras) * tipo_en(caja.get("tipos", []), dia) / 100 / 365
    return max(saldo, 0.0)


def pct_plan(plan, tramo):
    """% de la caja según el plan escalonado; None si el plan ya no da cantidad."""
    claves = sorted(int(k) for k in plan)
    if tramo > claves[-1]:
        return None
    return plan[str(tramo)] if str(tramo) in plan else None


# ------------------------------------------------------------------ avisos
def enviar(titulo, mensaje, prioridad=4, etiquetas=("chart_with_downwards_trend",)):
    tema = os.environ.get("NTFY_TOPIC", "").strip()
    print(f"--- AVISO: {titulo}\n{mensaje}\n")
    if not tema or os.environ.get("SIN_AVISOS"):
        return
    cuerpo = json.dumps({"topic": tema, "title": titulo, "message": mensaje,
                         "priority": prioridad, "tags": list(etiquetas)}).encode("utf-8")
    req = urllib.request.Request("https://ntfy.sh/", data=cuerpo,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        r.read()


# --------------------------------------------------------- funcionamiento
class Monitor:
    def __init__(self, config, estado, td, ahora):
        self.c = config
        self.e = estado
        self.td = td
        self.ahora = ahora
        self.eurusd = None  # se pide como mucho una vez por revisión

    def fuente(self, activo):
        sel = self.e["activos"].get(activo["id"], {}).get("fuente")
        for f in activo["fuentes"]:
            if f["symbol"] == sel:
                return f
        return None

    def activa_en(self, activo, momento):
        f = self.fuente(activo)
        if f is None:
            return None
        if f.get("solo_horario_eeuu") and not eeuu_abierto(momento):
            return None
        return f

    def coste_en(self, activos, momento):
        """Créditos de una revisión de estos activos en ese momento (con EUR/USD si hace falta)."""
        fs = [f for f in (self.activa_en(a, momento) for a in activos) if f]
        return len(fs) + (1 if any(f.get("a_eur") for f in fs) else 0)

    def a_eur(self, f, valor):
        if not f.get("a_eur"):
            return valor
        if self.eurusd is None:
            self.eurusd = self.td.precio({"symbol": "EUR/USD"})
        return valor / self.eurusd

    def resolver(self, activo):
        """Elige la primera fuente que funcione y arranca el pico desde el histórico."""
        ea = self.e["activos"].get(activo["id"])
        if ea and ea.get("fuente") and ea.get("pico"):
            return True
        hoy = self.ahora.date().isoformat()
        if self.e.setdefault("fallos", {}).get(activo["id"]) == hoy:
            return False  # ya falló hoy: no gastar más créditos, se reintenta mañana
        errores = []
        for f in activo["fuentes"]:
            try:
                cierres = self.td.historico(f, self.c["historico_dias"])
                if f.get("a_eur"):
                    fx = dict(self.td.historico({"symbol": "EUR/USD"}, self.c["historico_dias"]))
                    ult = None
                    conv = []
                    for d, v in cierres:
                        ult = fx.get(d, ult)
                        if ult:
                            conv.append((d, v / ult))
                    cierres = conv
                if len(cierres) < 20:
                    raise ValueError(f"{f['symbol']}: pocos datos")
                est = arrancar_desde_historico(cierres, self.c["tramo_pct"], self.c["rebote_pct"])
                est["fuente"] = f["symbol"]
                self.e["activos"][activo["id"]] = est
                print(f"{activo['nombre']}: usando {f['symbol']}; pico {num(est['pico'])} "
                      f"({est['fecha_pico']}), suelo {num(est['suelo'])}, tramo ya pasado -{est['tramo_avisado']}%")
                return True
            except Cupo:
                raise
            except Exception as ex:  # plan gratis sin ese mercado, etc.
                errores.append(str(ex))
        print(f"{activo['nombre']}: ninguna fuente funciona -> {errores}")
        self.e["fallos"][activo["id"]] = hoy
        return False

    def revisar(self, activos, hoy_iso):
        alertas = []
        for a in activos:
            f = self.fuente(a)
            f = self.activa_en(a, self.ahora)
            if f is None:
                continue
            try:
                p = self.a_eur(f, self.td.precio(f))
            except Cupo:
                raise
            except Exception as ex:
                print(f"{a['nombre']}: error al leer precio -> {ex}")
                continue
            est = self.e["activos"][a["id"]]
            est["ultimo_precio"], est["ultima_lectura"] = p, self.ahora.isoformat(timespec="minutes")
            tramo = actualizar(est, p, hoy_iso, self.c["tramo_pct"], self.c["rebote_pct"])
            if tramo:
                alertas.append((a, f, tramo, p, dict(est)))
        return alertas

    def apertura(self, activos):
        lineas = []
        for a in activos:
            f = self.fuente(a)
            if f is None:
                continue
            try:
                q = self.td.quote(f)
                cierre_ant = float(q["previous_close"])
                actual = float(q["close"])
                pct = (actual - cierre_ant) / cierre_ant * 100
                signo = "🟢 en positivo" if pct >= 0 else "🔴 en negativo"
                if f.get("solo_horario_eeuu") and not eeuu_abierto(self.ahora):
                    lineas.append(f"{a['nombre']}: aún no abre (EE. UU. abre a las 15:30); "
                                  f"ayer cerró {'+' if pct >= 0 else ''}{num(pct)} %")
                else:
                    lineas.append(f"{a['nombre']}: {signo} ({'+' if pct >= 0 else ''}{num(pct)} % "
                                  f"respecto al cierre anterior)")
            except Cupo:
                raise
            except Exception as ex:
                lineas.append(f"{a['nombre']}: no he podido leerlo ({ex})")
        return lineas


def mensaje_alerta(a, f, tramo, precio, est, cantidad, pct, caja):
    moneda = "$" if f["moneda"] == "USD" and not f.get("a_eur") else "€"
    caida = (precio - est["pico"]) / est["pico"] * 100
    titulo = f"{a['nombre']}: -{tramo} % desde el pico"
    txt = [f"Caída: {num(caida)} % desde el pico ({f['etiqueta']}).",
           f"Precio actual: {num(precio)} {moneda}",
           f"Pico: {num(est['pico'])} {moneda} el {fecha_es(est['fecha_pico'])}"]
    if caja is None:
        txt.append("Caja: no configurada.")
    elif pct is None:
        txt.append(f"Crisis seria: según tu plan, la caja ya debería estar gastada (caja estimada {num(caja, 0)} €).")
    else:
        txt.append(f"Caja estimada: {num(caja, 0)} €. Tu plan en este tramo: {pct} % → unos {num(cantidad, 0)} €.")
    txt.append("Solo es un aviso: tú decides.")
    return titulo, "\n".join(txt)


def principal():
    forzar = "--forzar" in sys.argv
    if "--sin-avisos" in sys.argv:
        os.environ["SIN_AVISOS"] = "1"
    c = cargar(RUTA_CONFIG, None)
    tz = ZoneInfo(c["zona_horaria"])
    ahora = datetime.now(tz)
    if os.environ.get("AHORA"):  # solo para pruebas
        ahora = datetime.fromisoformat(os.environ["AHORA"]).replace(tzinfo=tz)
    m = ahora.hour * 60 + ahora.minute
    dentro = (ahora.weekday() in c["horario"]["dias"]
              and hhmm(c["horario"]["inicio"]) <= m <= hhmm(c["horario"]["fin"]))
    if not dentro and not forzar:
        print(f"Fuera de horario ({ahora:%a %H:%M}). Nada que hacer.")
        return

    clave = os.environ.get("TWELVE_DATA_KEY", "").strip()
    if not clave:
        sys.exit("Falta el secreto TWELVE_DATA_KEY.")

    estado = cargar(RUTA_ESTADO, {})
    estado.setdefault("activos", {})
    hoy_iso = ahora.date().isoformat()
    if estado.get("creditos", {}).get("fecha") != hoy_iso:
        estado["creditos"] = {"fecha": hoy_iso, "usados": 0}
    cupo = c["cupo_diario"] - c["margen_cupo"]
    td = TwelveData(clave, estado, cupo)

    caja_txt = os.environ.get("CAJA_JSON", "").strip()
    caja_cfg = json.loads(caja_txt) if caja_txt else cargar(RUTA_CAJA, None)

    core = [a for a in c["activos"] if a["rol"] == "core"]
    sat = [a for a in c["activos"] if a["rol"] != "core"]

    try:
        # 1) Arranque (una vez por activo): primero el core.
        listos_core = [a for a in core if Monitor(c, estado, td, ahora).resolver(a)]
        listos_sat = []
        for a in sat:
            try:
                if Monitor(c, estado, td, ahora).resolver(a):
                    listos_sat.append(a)
            except Cupo:
                print(f"{a['nombre']}: sin cupo para arrancarlo hoy (el core va primero).")

        # 2) Aviso de apertura, una vez al día desde las 7:31.
        mon = Monitor(c, estado, td, ahora)
        if estado.get("apertura") != hoy_iso and dentro:
            lineas = mon.apertura(listos_core)
            try:
                lineas += mon.apertura(listos_sat)
            except Cupo:
                lineas.append("Nvidia: sin cupo, la salto (el core va primero).")
            estado["apertura"] = hoy_iso
            enviar(f"Apertura {ahora:%d-%m-%Y}", "\n".join(lineas), prioridad=3,
                   etiquetas=("sunrise",))

        # 3) Revisiones: tantas como quepan en el cupo, core primero.
        paso = timedelta(minutes=c["minutos_entre_ejecuciones"])
        limite = ahora.replace(hour=hhmm(c["horario"]["fin"]) // 60,
                               minute=hhmm(c["horario"]["fin"]) % 60)

        def futuro(activos, desde):
            """Créditos que harán falta en las próximas ejecuciones de hoy."""
            t, total = desde + paso, 0
            while t <= limite:
                total += mon.coste_en(activos, t)
                t += paso
            return total

        vueltas = max(1, c["max_revisiones_por_ejecucion"])
        for i in range(vueltas):
            mon = Monitor(c, estado, td, ahora)
            if i > 0:
                # Vuelta extra a mitad de intervalo solo si sobra cupo para todo el día.
                espera = paso / vueltas
                extra = mon.coste_en(listos_core + listos_sat, ahora + espera)
                necesario = futuro(listos_core + listos_sat, ahora) + extra
                if extra == 0 or td.quedan() < necesario:
                    break
                if not os.environ.get("AHORA"):
                    time.sleep(espera.total_seconds())
                    ahora = datetime.now(tz)
                else:
                    ahora = ahora + espera
                mon = Monitor(c, estado, td, ahora)
            c_core = mon.coste_en(listos_core, ahora)
            c_todo = mon.coste_en(listos_core + listos_sat, ahora)
            # El satélite solo entra si, después, queda cupo para el core el resto del día.
            incluir_sat = bool(listos_sat) and (
                td.quedan() - c_todo >= futuro(listos_core, ahora))
            if listos_sat and not incluir_sat and c_todo > c_core:
                print("Cupo justo: me salto Nvidia para no quitarle consultas al core.")
            alertas = mon.revisar(listos_core, hoy_iso)
            if incluir_sat:
                try:
                    alertas += mon.revisar(listos_sat, hoy_iso)
                except Cupo:
                    print("Sin cupo para Nvidia.")
            procesar_alertas(alertas, c, caja_cfg, ahora.date())
    except Cupo:
        print("Cupo diario de Twelve Data agotado: paro hasta mañana.")
    finally:
        estado["ultima_ejecucion"] = datetime.now(tz).isoformat(timespec="minutes")
        guardar(RUTA_ESTADO, estado)
        print(f"Créditos usados hoy: {estado['creditos']['usados']} de {c['cupo_diario']}")


def procesar_alertas(alertas, c, caja_cfg, hoy):
    if not alertas:
        return
    caja = caja_estimada(caja_cfg, hoy)
    plan = c["plan_escalonado_pct_caja"]
    core = [x for x in alertas if next(a for a in c["activos"] if a["id"] == x[0]["id"])["rol"] == "core"]
    sat = [x for x in alertas if x not in core]
    disponible = caja
    # Core primero. Si caen los dos a la vez: una sola cantidad, repartida 80/20.
    if len(core) > 1 and caja is not None:
        tramo_max = max(x[2] for x in core)
        pct = pct_plan(plan, tramo_max)
        total = caja * pct / 100 if pct is not None else 0
        reparto = c["reparto_core_si_caen_a_la_vez"]
        for a, f, tramo, p, est in core:
            cant = total * reparto.get(a["id"], 0) / 100
            enviar(*mensaje_alerta(a, f, tramo, p, est, cant, pct, caja))
        disponible = caja - total
    else:
        for a, f, tramo, p, est in core:
            pct = pct_plan(plan, tramo)
            cant = caja * pct / 100 if (caja is not None and pct is not None) else 0
            enviar(*mensaje_alerta(a, f, tramo, p, est, cant, pct, caja))
            if caja is not None:
                disponible = caja - cant
    # Satélite con lo que quede después del core.
    for a, f, tramo, p, est in sat:
        pct = pct_plan(plan, tramo)
        cant = disponible * pct / 100 if (disponible is not None and pct is not None) else 0
        enviar(*mensaje_alerta(a, f, tramo, p, est, cant, pct, disponible))


if __name__ == "__main__":
    principal()
