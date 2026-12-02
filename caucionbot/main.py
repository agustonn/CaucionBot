"""CLI: python -m caucionbot.main {probe|check|run}"""
import argparse
import json
import logging
import sys
import time
import urllib.error
from datetime import datetime, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import Config
from .iol import IOLError
from .notify import avisar
from .ppi import PPIError
from .store import Store
from .strategy import decidir, elegir, evaluar

try:
    TZ = ZoneInfo("America/Argentina/Buenos_Aires")
except ZoneInfoNotFoundError:
    # Windows no trae base de husos horarios. Argentina es UTC-3 fijo (sin horario de verano).
    TZ = timezone(timedelta(hours=-3), "ART")
log = logging.getLogger("caucionbot")


def ahora():
    return datetime.now(TZ)


def crear_broker(cfg):
    if cfg.broker == "ppi":
        if not all((cfg.ppi_authorized_client, cfg.ppi_client_key, cfg.ppi_key, cfg.ppi_secret)):
            raise SystemExit("Faltan PPI_AUTHORIZED_CLIENT / PPI_CLIENT_KEY / PPI_KEY / PPI_SECRET (ver .env.example)")
        from .ppi import PPIBroker
        return PPIBroker(cfg)
    if cfg.broker == "iol":
        if not cfg.iol_user or not cfg.iol_pass:
            raise SystemExit("Faltan IOL_USER / IOL_PASS (ver .env.example)")
        from .iol import IOLBroker
        return IOLBroker(cfg)
    raise SystemExit(f"BROKER desconocido: {cfg.broker}")


def cotizacion(cfg, broker, hoy):
    quotes = broker.cotizaciones(hoy)
    # Descarta precios viejos (feriados, antes de la primera operación del día)
    quotes = [q for q in quotes if not q.fecha or q.fecha == hoy.isoformat()]
    return elegir(quotes, cfg.min_monto_operado)


def estado_de(cfg, store, hoy, q):
    """Estado del mercado según la regla de disparada (ver strategy.evaluar)."""
    if q is None:
        return None
    serie = q.serie
    if not serie:  # broker sin intradiario (IOL): usamos nuestras muestras, sin volumen
        serie = [(ts[11:16], t, 0.0) for ts, t in store.db.execute(
            "SELECT ts, tna FROM muestras WHERE fecha=? ORDER BY ts", (hoy.isoformat(),))]
    previas = store.medianas_previas(hoy, cfg.dias_historia, cfg.ventana)
    return evaluar(serie, cfg, median(previas) if previas else None)


HECHO, ERROR, SIN_RESPUESTA = "hecho", "error", "sin_respuesta"


def ejecutar(cfg, broker, store, t, d, q, preguntar=None):
    """Envía (o simula, o avisa, o pregunta) un tramo. Devuelve HECHO, ERROR o SIN_RESPUESTA."""
    msg = (f"Caución colocadora {d.plazo_dias}d ({q.simbolo}) por ${d.monto:,.0f} "
           f"a TNA mínima {d.tasa_limite:.2f}% en {broker.nombre}. {d.motivo}")
    if cfg.dry_run:
        avisar(cfg, "[SIMULACIÓN] " + msg)
        store.guardar_tramo(t, d, "dry_run", "simulada")
        return HECHO
    if cfg.modo == "confirmar":
        if preguntar is None:
            from .confirmar import preguntar
        avisar(cfg, "Esperando tu confirmación en la consola: " + msg)
        resp = preguntar(msg, cfg.confirmar_seg)
        if resp is None:
            return SIN_RESPUESTA  # vuelve a preguntar en la próxima evaluación si sigue la disparada
        if not resp:
            store.guardar_tramo(t, d, "confirmar", "error: rechazado por el usuario")
            avisar(cfg, "Rechazaste la orden. No envío más tramos hoy.")
            return ERROR
    if cfg.modo in ("auto", "confirmar"):
        ext_id = f"caucionbot-{t:%Y%m%d}-{d.tramo}"
        try:
            orden = broker.colocar_caucion(d.monto, d.tasa_limite, d.plazo_dias, q.simbolo, ext_id)
            store.guardar_tramo(t, d, "auto", orden)
            avisar(cfg, "Orden enviada. " + msg)
            return HECHO
        except NotImplementedError as e:
            log.warning("%s. Paso a modo alerta.", e)
        except Exception as e:  # nunca reintentar a ciegas una orden con plata
            store.guardar_tramo(t, d, "auto", f"error: {e}")
            avisar(cfg, f"Falló la orden ({e}). No envío más tramos hoy. Revisá: {msg}")
            return ERROR
    avisar(cfg, f"COLOCÁ AHORA en {broker.nombre}. " + msg)
    store.guardar_tramo(t, d, "alerta", "avisado")
    return HECHO


def paso_ventana(cfg, broker, store, t, q, llego_limite, preguntar=None):
    """Evalúa la ventana. Devuelve True si el día terminó."""
    hoy = t.date()
    est = estado_de(cfg, store, hoy, q)
    hechas = store.tramos_de(hoy, simulados=cfg.dry_run)
    colocadas, montos = [r[2] for r in hechas], [r[1] for r in hechas]
    plazo = q.plazo_dias if q else 0
    # Primero decidimos con saldo "infinito" para no consultar la cuenta cada 15 s
    d = decidir(est, plazo, float("inf"), cfg, llego_limite, colocadas, montos)
    if d.colocar:
        disponible = broker.pesos_disponibles()
        if cfg.dry_run:  # en simulación el saldo no baja solo: descontamos lo "colocado"
            disponible -= sum(montos)
        d = decidir(est, plazo, disponible, cfg, llego_limite, colocadas, montos)
    log.info("%s | %s", t.strftime("%H:%M:%S"), d.motivo)
    if d.colocar:
        r = ejecutar(cfg, broker, store, t, d, q, preguntar)
        if r == ERROR or (r == HECHO and d.tramo >= cfg.tramos_max):
            return True
    return llego_limite


def cierre(cfg, broker, store, hoy, q):
    """Fin del día: estado de las órdenes y guardar el intradiario para calibrar."""
    if q is not None and q.serie:
        store.guardar_intradia(q)
        log.info("Intradiario de %s guardado (%d puntos, máx %.2f%%)", q.simbolo, len(q.serie),
                 max(t for _, t, _ in q.serie))
    for tramo, monto, tasa, modo, resultado in store.tramos_de(hoy):
        if modo != "auto":
            continue
        try:
            estado = broker.estado_orden(json.loads(resultado))
        except Exception as e:
            estado = f"no pude consultar ({e})"
        avisar(cfg, f"Tramo {tramo}: ${monto:,.0f} a TNA mín {tasa:.2f}% -> estado {estado}")


ERRORES_RED = (IOLError, PPIError, urllib.error.URLError, TimeoutError, ConnectionError, KeyError, ValueError)


def run(cfg, broker, store, now=ahora, sleep=time.sleep, preguntar=None):
    hoy = now().date()
    if hoy.weekday() >= 5 or broker.es_feriado():
        log.info("Hoy no hay mercado, nada que hacer.")
        return
    if store.errores_de(hoy) or len(store.tramos_de(hoy, simulados=cfg.dry_run)) >= cfg.tramos_max:
        log.info("Hoy ya se colocaron todos los tramos o hubo un error, salgo.")
        return
    q = None
    while True:
        t = now()
        if t.time() < cfg.inicio:
            sleep(min(cfg.cada_seg, (datetime.combine(hoy, cfg.inicio, TZ) - t).total_seconds() + 1))
            continue
        if t.time() > cfg.limite:
            log.info("Pasó la hora límite.")
            break
        en_ventana = t.time() >= cfg.ventana
        paso = cfg.cada_seg_ventana if en_ventana else cfg.cada_seg
        try:
            q = cotizacion(cfg, broker, hoy) or q
            if q:
                store.guardar_muestra(t, q)
                log.debug("%s %s %sd %.2f%% (%s) vol %.0f", t.strftime("%H:%M:%S"), q.simbolo,
                          q.plazo_dias, q.tna, q.hora, q.monto_operado)
            if en_ventana:
                llego_limite = (t + timedelta(seconds=paso)).time() > cfg.limite
                if paso_ventana(cfg, broker, store, t, q, llego_limite, preguntar):
                    break
        except ERRORES_RED as e:
            log.warning("Error consultando %s: %s", broker.nombre, e)
        sleep(paso)
    # Después del cierre (17:00) el intradiario ya está completo
    fin = datetime.combine(hoy, cfg.limite, TZ) + timedelta(minutes=4)
    espera = (fin - now()).total_seconds()
    if espera > 0:
        sleep(espera)
    try:
        q = cotizacion(cfg, broker, hoy) or q
    except ERRORES_RED as e:
        log.warning("Error en el cierre: %s", e)
    cierre(cfg, broker, store, hoy, q)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="caucionbot")
    ap.add_argument("cmd", choices=["doctor", "probe", "check", "run", "orden", "aviso"],
                    help="doctor: diagnóstico de PPI | probe: lo que devuelve el broker | "
                         "check: una evaluación | run: el día completo | "
                         "orden: coloca UNA caución ahora, pidiendo confirmación | "
                         "aviso: manda un mensaje de prueba por Telegram")
    ap.add_argument("--monto", type=float, help="orden: pesos a colocar (por defecto MONTO_MIN)")
    ap.add_argument("--budget", action="store_true", help="doctor: pedir también un presupuesto (no confirma)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    handlers = [logging.StreamHandler()]
    if a.cmd in ("run", "orden"):  # el log también queda en archivo, para revisarlo después
        handlers.append(logging.FileHandler("caucionbot.log", encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    if a.cmd == "doctor":
        from .doctor import doctor
        doctor(con_budget=a.budget)
        return
    cfg = Config.from_env()
    if a.cmd == "aviso":
        if not (cfg.telegram_token and cfg.telegram_chat):
            raise SystemExit("Faltan TELEGRAM_TOKEN / TELEGRAM_CHAT_ID en el .env")
        avisar(cfg, "CaucionBot: prueba de aviso OK")
        print("Enviado. Si no te llegó, revisá el token y el chat id.")
        return
    if a.cmd == "run" and cfg.modo == "confirmar" and not cfg.dry_run and not sys.stdin.isatty():
        # En un servidor nadie puede contestar: el silencio se tomaría como "no" y cortaría el día
        avisar(cfg, "CaucionBot NO arrancó: MODO=confirmar necesita una consola. "
                    "En el servidor usá MODO=auto (o MODO=alerta).")
        raise SystemExit(2)
    broker = crear_broker(cfg)

    if a.cmd == "probe":
        if cfg.broker == "ppi":
            from .ppi import resumen_probe
            print(resumen_probe(broker))
        else:
            raw = broker.client.cauciones(cfg.panel)
            print(json.dumps(raw, indent=2, ensure_ascii=False)[:5000])
            for q in broker.cotizaciones():
                print(f"  {q.simbolo:>12} {q.plazo_dias:>3}d TNA {q.tna:6.2f}% monto {q.monto_operado:,.0f} {q.fecha}")
            print(f"Pesos disponibles: {broker.pesos_disponibles():,.2f}")
        return

    store = Store(cfg.db_path)
    if a.cmd == "check":
        t = ahora()
        q = cotizacion(cfg, broker, t.date())
        est = estado_de(cfg, store, t.date(), q)
        hechas = store.tramos_de(t.date(), simulados=cfg.dry_run)
        d = decidir(est, q.plazo_dias if q else 0, broker.pesos_disponibles(), cfg, False,
                    [r[2] for r in hechas], [r[1] for r in hechas])
        print(f"{t:%H:%M} {q.simbolo if q else 'sin cotización'}\n{est.texto() if est else ''}\ndecisión: {d.motivo}")
        return

    if a.cmd == "orden":
        orden_manual(cfg, broker, a.monto)
        return

    run(cfg, broker, store)


def orden_manual(cfg, broker, monto=None, preguntar=None, sleep=time.sleep, now=ahora):
    """Coloca una caución ahora mismo (para probar el circuito). Siempre pide confirmación."""
    if preguntar is None:
        from .confirmar import preguntar
    t = now()
    q = cotizacion(cfg, broker, t.date())
    if not q:
        log.error("No hay cotización de caución de hoy para el plazo al próximo hábil. ¿Está abierta la rueda?")
        return None
    disponible = broker.pesos_disponibles()
    monto = int(monto or cfg.monto_min)
    log.info("Plazo %sd (%s): última TNA %.2f%% a las %s. Pesos disponibles: %s",
             q.plazo_dias, q.simbolo, q.tna, q.hora or "?", f"{disponible:,.0f}")
    if monto < cfg.monto_min:
        log.error("El monto %s es menor al mínimo %s.", f"{monto:,}", f"{cfg.monto_min:,.0f}")
        return None
    if monto > disponible:
        log.error("No alcanza el saldo: querés %s y hay %s disponibles.", f"{monto:,}", f"{disponible:,.0f}")
        return None
    tasa = round(q.tna - cfg.slippage_pp, 2)
    msg = (f"PRUEBA: caución colocadora {q.plazo_dias}d ({q.simbolo}) por ${monto:,} "
           f"a TNA mínima {tasa:.2f}% en {broker.nombre}")
    if not preguntar(msg, 120):
        log.info("No confirmaste, no envío nada.")
        return None
    try:
        orden = broker.colocar_caucion(monto, tasa, q.plazo_dias, q.simbolo, f"caucionbot-{t:%Y%m%d-%H%M%S}")
    except Exception as e:
        avisar(cfg, f"La orden de prueba falló: {e}")
        return None
    avisar(cfg, f"Orden enviada: {json.dumps(orden, ensure_ascii=False, default=str)}")
    estado = "?"
    for _ in range(9):  # seguimiento ~90 s
        sleep(10)
        try:
            estado = broker.estado_orden(orden)
        except Exception as e:
            estado = f"no pude consultar ({e})"
        log.info("Estado de la orden: %s", estado)
        if any(x in str(estado).upper() for x in ("EJECUT", "CANCEL", "RECHAZ", "ANULAD", "COMPLET")):
            break
    avisar(cfg, f"Estado final de la orden de prueba: {estado}")
    return orden


if __name__ == "__main__":
    main()
