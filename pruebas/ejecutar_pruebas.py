"""
Pruebas de integración y validación (taller Semana 13).

Ejecuta los casos PI-01 a PI-15 y PI-19 a PI-27 contra la app levantada con Docker Compose y guarda la evidencia
de cada uno: peticiones y respuestas HTTP, consultas a PostgreSQL y correos recibidos en Mailpit.
Un caso es PASS solo si la respuesta Y el efecto en el componente conectado son los esperados.

Desde la raíz del repositorio, con la app en marcha (docker compose up -d):

    python pruebas/ejecutar_pruebas.py              # restablece los datos de prueba y ejecuta todo
    python pruebas/ejecutar_pruebas.py --sin-reset  # ejecuta sobre el estado actual

Restablecer = docker compose exec backend python -m scripts.datos_demo, vaciar Mailpit y borrar las
cuentas creadas por PI-14 (correo prueba.s13.*@example.com). Las URL se toman de WEB_PORT y
MAIL_UI_PORT del .env (o de las variables WEB_URL y MAILPIT_URL).
Resultado: pruebas/resultados/<fecha-hora>/ con resumen.json, bitacora.md y PI-XX.json.
"""

import argparse
import json
import os
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from datetime import date, datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")

CONTRASENA = "Rural2026"
VALENTINA = "valentina.munoz@example.com"
CAMILA = "camila.rojas@example.com"
DIEGO = "diego.fuentes@example.com"
ROSA = "rosa.antinao@example.com"
JUAN_CARLOS = "juancarlos.millalonco@example.com"
LUIS = "luis.paillalef@example.com"
CORREO_SEBASTIAN = "sebastian.torres@example.com"
TELEFONO_SEBASTIAN = "+56955502004"

SENDERO = "Sendero al mirador del volcán Lanín"
PESCA = "Pesca con mosca en el río Trancura"
COCINA = "Cocina de fogón: catuto y sopaipillas"
CABALGATA = "Cabalgata por el valle del río Maichín"
PALAFITO = "Palafito sobre el canal"
HUERTA = "Un día en la huerta y el invernadero"
LICAN_RAY = "Cabañas Lican Ray"  # emprendimiento de Luis, sin experiencias en datos_demo
PASEO = "Paseo en bote por el lago Calafquén"  # experiencia que publica PI-22
CONCURRENCIA = "Salida de prueba de concurrencia"  # experiencia propia de PI-27


def leer_env() -> dict[str, str]:
    """Solo los puertos: el resto del .env (claves) no se lee."""
    valores = {}
    ruta = RAIZ / ".env"
    if ruta.exists():
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            clave, _, valor = linea.partition("=")
            if clave.strip() in ("WEB_PORT", "MAIL_UI_PORT"):
                valores[clave.strip()] = valor.split("#")[0].strip()
    return valores


ENV = leer_env()
# 127.0.0.1 y no "localhost": compose.yaml publica los puertos solo en IPv4 y en Windows "localhost" prueba
# primero ::1, que tarda ~2 s en fallar. Ese retraso falsearía los tiempos de la prueba de concurrencia (PI-27)
WEB = os.environ.get("WEB_URL", f"http://127.0.0.1:{ENV.get('WEB_PORT', '8080')}")
MAILPIT = os.environ.get("MAILPIT_URL", f"http://127.0.0.1:{ENV.get('MAIL_UI_PORT', '8025')}")


# --- Acceso a los componentes -------------------------------------------------------------------


def http(metodo: str, url: str, cuerpo=None, token: str | None = None, cabeceras: dict | None = None, crudo: bytes | None = None):
    datos = crudo if crudo is not None else (json.dumps(cuerpo).encode() if cuerpo is not None else None)
    peticion = urllib.request.Request(url, data=datos, method=metodo)
    peticion.add_header("Content-Type", "application/json")
    if token:
        peticion.add_header("Authorization", f"Bearer {token}")
    for k, v in (cabeceras or {}).items():
        peticion.add_header(k, v)
    try:
        with urllib.request.urlopen(peticion, timeout=30) as r:
            codigo, texto, tipo = r.status, r.read().decode("utf-8", "replace"), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        codigo, texto, tipo = e.code, e.read().decode("utf-8", "replace"), e.headers.get("Content-Type", "")
    try:
        return codigo, json.loads(texto), tipo
    except ValueError:
        return codigo, texto, tipo


def psql(sql: str) -> list[list[str]]:
    """Consulta de solo lectura (o de limpieza) dentro del contenedor db; las credenciales no salen del contenedor."""
    salida = subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "sh", "-c",
         'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -F "|" -c "$1"', "sh", sql],
        cwd=RAIZ, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    return [fila.split("|") for fila in salida.strip().splitlines() if fila]


def uno(sql: str) -> str:
    filas = psql(sql)
    return filas[0][0] if filas else ""


def correos() -> list[dict]:
    _, datos, _ = http("GET", f"{MAILPIT}/api/v1/messages?limit=500")
    return [{"para": [d["Address"] for d in m["To"]], "asunto": m["Subject"]} for m in datos.get("messages", [])]


def esperar_correo(para: str, asunto: str, segundos: float = 8) -> dict | None:
    """Los avisos se envían en segundo plano (BackgroundTasks): se espera un momento a que lleguen."""
    limite = time.time() + segundos
    while time.time() < limite:
        for m in correos():
            if para in m["para"] and m["asunto"].startswith(asunto):
                return m
        time.sleep(0.5)
    return None


def contar_correos(para: str, asunto: str) -> int:
    return sum(1 for m in correos() if para in m["para"] and m["asunto"].startswith(asunto))


def sql_texto(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def id_experiencia(titulo: str) -> int:
    return int(uno(f"SELECT id FROM experiencias WHERE titulo = {sql_texto(titulo)}"))


def cupos(experiencia_id: int) -> dict[str, int]:
    _, dias, _ = http("GET", f"{WEB}/api/experiencias/{experiencia_id}/disponibilidad")
    return {d["fecha"]: d["cupos"] for d in dias}


def total_reservas() -> int:
    return int(uno("SELECT count(*) FROM reservas"))


def descargar(ruta: str) -> tuple[int, bytes, str]:
    """GET binario por nginx (las fotos se sirven en /api/uploads/...)."""
    try:
        with urllib.request.urlopen(f"{WEB}{ruta}", timeout=30) as r:
            return r.status, r.read(), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "")


def en_backend(codigo: str, *args: str) -> str:
    """Ejecuta Python dentro del contenedor backend (Pillow y la ruta de uploads solo existen ahí)."""
    return subprocess.run(["docker", "compose", "exec", "-T", "backend", "python", "-c", codigo, *args],
                          cwd=RAIZ, capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


def archivos_en_disco(carpeta: str) -> int:
    return int(en_backend("import sys; from pathlib import Path; from app.core.config import settings; "
                          "d = Path(settings.UPLOADS_DIR) / sys.argv[1]; print(len(list(d.glob('*'))) if d.exists() else 0)",
                          carpeta))


def formato_en_disco(url: str) -> tuple[str, int, int]:
    """Formato y medidas de una foto de experiencia tal como quedó guardada."""
    formato, ancho, alto = en_backend(
        "import sys; from pathlib import Path; from PIL import Image; from app.core.config import settings\n"
        "with Image.open(Path(settings.UPLOADS_DIR) / 'experiencias' / Path(sys.argv[1]).name) as i: print(i.format, *i.size)",
        url).split()
    return formato, int(ancho), int(alto)


def png(ancho: int, alto: int, color: tuple[int, int, int]) -> bytes:
    """PNG de un solo color generado con la biblioteca estándar (no hace falta Pillow en el equipo de pruebas)."""
    def bloque(tipo: bytes, datos: bytes) -> bytes:
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos) & 0xFFFFFFFF)
    filas = (b"\x00" + bytes(color) * ancho) * alto
    return (b"\x89PNG\r\n\x1a\n" + bloque(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 2, 0, 0, 0))
            + bloque(b"IDAT", zlib.compress(filas, 9)) + bloque(b"IEND", b""))


def multipart(campo: str, nombre: str, contenido: bytes, tipo: str) -> tuple[bytes, str]:
    limite = uuid.uuid4().hex
    cuerpo = (f'--{limite}\r\nContent-Disposition: form-data; name="{campo}"; filename="{nombre}"\r\n'
              f"Content-Type: {tipo}\r\n\r\n").encode() + contenido + f"\r\n--{limite}--\r\n".encode()
    return cuerpo, f"multipart/form-data; boundary={limite}"


def dia(desde_hoy: int) -> str:
    return (date.today() + timedelta(days=desde_hoy)).isoformat()


def emprendimiento_de(correo: str, nombre: str | None = None) -> int:
    filtro = f" AND e.nombre = {sql_texto(nombre)}" if nombre else ""
    valor = uno(f"SELECT e.id FROM emprendimientos e JOIN usuarios u ON u.id = e.usuario_id "
                f"WHERE u.correo = {sql_texto(correo)}{filtro} ORDER BY e.id LIMIT 1")
    if not valor:
        raise Bloqueado(f"No hay emprendimiento de {correo}" + (f" llamado «{nombre}»" if nombre else ""))
    return int(valor)


# --- Registro de un caso ------------------------------------------------------------------------


class Bloqueado(Exception):
    pass


class Caso:
    def __init__(self, meta: dict):
        self.meta = meta
        self.pasos: list[dict] = []
        self.verificaciones: list[tuple[str, bool]] = []
        self.observado: list[str] = []
        self.tokens: dict[str, str] = {}

    def token(self, correo: str) -> str:
        if correo not in self.tokens:
            codigo, r, _ = http("POST", f"{WEB}/api/auth/login", {"identificador": correo, "contrasena": CONTRASENA})
            if codigo != 200:
                raise Bloqueado(f"No se pudo iniciar sesión con {correo} (HTTP {codigo})")
            self.tokens[correo] = r["access_token"]
        return self.tokens[correo]

    def api(self, metodo: str, ruta: str, cuerpo=None, como: str | None = None, cabeceras=None, crudo=None, nota=""):
        token = self.token(como) if como else None
        codigo, respuesta, tipo = http(metodo, f"{WEB}/api{ruta}", cuerpo, token, cabeceras, crudo)
        resumen = respuesta if not isinstance(respuesta, str) else respuesta[:300]
        self.pasos.append({
            "peticion": f"{metodo} /api{ruta}", "usuario": como or "(sin sesión)", "cuerpo": cuerpo if crudo is None else crudo.decode(),
            "cabeceras_extra": cabeceras or {}, "codigo": codigo, "respuesta": resumen, "nota": nota,
        })
        return codigo, respuesta

    def subir(self, metodo: str, ruta: str, campo: str, nombre: str, contenido: bytes, tipo: str, como: str | None = None, nota=""):
        """Envía un archivo como multipart/form-data; en la evidencia queda su nombre y tamaño, no los bytes."""
        cuerpo, content_type = multipart(campo, nombre, contenido, tipo)
        token = self.token(como) if como else None
        codigo, respuesta, _ = http(metodo, f"{WEB}/api{ruta}", token=token, cabeceras={"Content-Type": content_type}, crudo=cuerpo)
        self.pasos.append({
            "peticion": f"{metodo} /api{ruta}", "usuario": como or "(sin sesión)",
            "archivo": f"{campo}={nombre} ({tipo}, {len(contenido)} bytes)", "codigo": codigo,
            "respuesta": respuesta if not isinstance(respuesta, str) else respuesta[:300], "nota": nota,
        })
        return codigo, respuesta

    def web(self, ruta: str):
        codigo, respuesta, tipo = http("GET", f"{WEB}{ruta}")
        self.pasos.append({"peticion": f"GET {ruta} (nginx)", "codigo": codigo, "content_type": tipo,
                           "respuesta": respuesta[:120] if isinstance(respuesta, str) else respuesta})
        return codigo, respuesta, tipo

    def bd(self, descripcion: str, sql: str):
        filas = psql(sql)
        self.pasos.append({"consulta_bd": descripcion, "sql": sql, "filas": filas})
        return filas

    def ver(self, descripcion: str, condicion: bool):
        self.verificaciones.append((descripcion, bool(condicion)))

    def obs(self, texto: str):
        self.observado.append(texto)

    def resultado(self, estado: str | None = None, motivo: str = "") -> dict:
        if estado is None:
            estado = "PASS" if self.verificaciones and all(ok for _, ok in self.verificaciones) else "FAIL"
        return {
            **self.meta,
            "estado": estado,
            "obtenido": " ".join(self.observado) + (f" {motivo}" if motivo else ""),
            "verificaciones": [{"descripcion": d, "ok": ok} for d, ok in self.verificaciones],
            "fallidas": [d for d, ok in self.verificaciones if not ok],
            "pasos_ejecutados": self.pasos,
        }


def mensaje(r) -> str:
    """detail de FastAPI: texto, {campo, mensaje} o lista de errores de validación."""
    if not isinstance(r, dict):
        return str(r)
    d = r.get("detail")
    if isinstance(d, dict):
        return d.get("mensaje", "")
    if isinstance(d, list):
        return "; ".join(f"{'.'.join(map(str, e.get('loc', [])))}: {e.get('msg')}" for e in d)
    return str(d)


# Datos que pasan de un caso a otro (la reserva de PI-01 se usa en los flujos siguientes)
ESTADO: dict = {}


# --- Flujo A: solicitar una reserva -------------------------------------------------------------


def pi_01(c: Caso):
    exp = id_experiencia(SENDERO)
    codigo, detalle = c.api("GET", f"/experiencias/{exp}")
    precio, capacidad = float(detalle["precio_por_persona"]), detalle["capacidad_maxima"]
    dias = cupos(exp)
    fecha = next((f for f, n in sorted(dias.items()) if n >= 3), None)
    if fecha is None:
        raise Bloqueado("El sendero no tiene ningún día con 3 o más cupos")
    antes, reservas_antes = dias[fecha], total_reservas()
    codigo, r = c.api("POST", "/reservas", {"experiencia_id": exp, "fecha": fecha, "personas": 2,
                                            "metodo_pago": "transferencia", "correo": VALENTINA}, como=VALENTINA)
    c.ver("HTTP 201", codigo == 201)
    if codigo != 201:
        c.obs(f"HTTP {codigo}: {mensaje(r)}.")
        return
    ESTADO.update(reserva=r["id"], exp=exp, fecha=fecha, capacidad=capacidad, precio=precio)
    despues = cupos(exp)[fecha]
    fila = c.bd("Reserva guardada", f"SELECT estado, personas, total FROM reservas WHERE id = {r['id']}")
    c.ver("Estado pendiente", r["estado"] == "pendiente")
    c.ver("Total = precio × 2", float(r["total"]) == precio * 2)
    c.ver("Cupos del día descontados en 2", despues == antes - 2)
    c.ver("Fila en reservas con estado pendiente", fila and fila[0][0] == "pendiente")
    c.ver("Una reserva más en la base", total_reservas() == reservas_antes + 1)
    aviso_v = esperar_correo(VALENTINA, "Recibimos tu solicitud para")
    aviso_a = esperar_correo(ROSA, "Nueva solicitud de reserva")
    c.ver("Correo de acuse a la visitante", aviso_v)
    c.ver("Correo de aviso a la anfitriona", aviso_a)
    c.obs(f"HTTP 201, reserva #{r['id']} pendiente, total {r['total']:.0f} ({precio:.0f} × 2); "
          f"cupos del {fecha}: {antes} → {despues}; fila en BD = {fila[0] if fila else '—'}; "
          f"correos en Mailpit: visitante {'sí' if aviso_v else 'no'}, anfitriona {'sí' if aviso_a else 'no'}.")


def pi_02(c: Caso):
    if "reserva" not in ESTADO:
        raise Bloqueado("PI-01 no creó la reserva")
    rid, exp = ESTADO["reserva"], ESTADO["exp"]
    codigo, mias = c.api("GET", "/reservas/mias", como=VALENTINA)
    veces = sum(1 for x in mias if x["id"] == rid)
    codigo2, recibidas = c.api("GET", f"/experiencias/{exp}/reservas", como=ROSA)
    vista = next((x for x in recibidas if x["id"] == rid), None) if codigo2 == 200 else None
    filas = c.bd("Reservas de la visitante en el sendero",
                 f"SELECT count(*) FROM reservas r JOIN usuarios u ON u.id = r.visitante_id "
                 f"WHERE u.correo = {sql_texto(VALENTINA)} AND r.experiencia_id = {exp}")
    c.ver("Aparece exactamente una vez en Mis reservas", codigo == 200 and veces == 1)
    c.ver("La anfitriona la ve pendiente con el nombre de la visitante",
          vista and vista["estado"] == "pendiente" and vista["visitante"]["nombre"] == "Valentina Muñoz")
    c.ver("Una sola fila en la base", filas[0][0] == "1")
    c.obs(f"Mis reservas: {veces} vez; anfitriona: {'pendiente, ' + vista['visitante']['nombre'] if vista else 'no la ve'}; "
          f"filas en BD: {filas[0][0]}.")


def pi_03(c: Caso):
    exp = id_experiencia(PESCA)
    dias = cupos(exp)
    agotado = next((f for f, n in sorted(dias.items()) if n == 0), None)
    if agotado is None:
        raise Bloqueado("La pesca con mosca no tiene un día abierto con 0 cupos")
    antes = total_reservas()
    codigo, r = c.api("POST", "/reservas", {"experiencia_id": exp, "fecha": agotado, "personas": 1,
                                            "metodo_pago": "efectivo", "correo": VALENTINA}, como=VALENTINA)
    c.ver("HTTP 409", codigo == 409)
    c.ver("Mensaje de fecha sin cupos", mensaje(r) == "Esta fecha ya no tiene cupos disponibles. Elige otra")
    c.ver("No se crea reserva", total_reservas() == antes)
    c.ver("El día sigue con 0 cupos", cupos(exp)[agotado] == 0)
    c.obs(f"HTTP {codigo} «{mensaje(r)}»; reservas en BD {antes} → {total_reservas()}; cupos del {agotado}: 0 → {cupos(exp)[agotado]}.")


def pi_04(c: Caso):
    if "reserva" not in ESTADO:
        raise Bloqueado("PI-01 no creó la reserva")
    exp, fecha = ESTADO["exp"], ESTADO["fecha"]
    libres, antes = cupos(exp)[fecha], total_reservas()
    if libres < 1 or libres + 1 > ESTADO["capacidad"]:
        raise Bloqueado(f"El día {fecha} tiene {libres} cupos: no sirve para probar el límite")
    codigo, r = c.api("POST", "/reservas", {"experiencia_id": exp, "fecha": fecha, "personas": libres + 1,
                                            "metodo_pago": "transferencia", "correo": VALENTINA}, como=VALENTINA)
    esperado = f"Solo {'queda 1 cupo' if libres == 1 else f'quedan {libres} cupos'} para esta fecha"
    c.ver("HTTP 409", codigo == 409)
    c.ver("Mensaje con los cupos que quedan", mensaje(r) == esperado)
    c.ver("No se crea reserva", total_reservas() == antes)
    c.ver("Los cupos no cambian", cupos(exp)[fecha] == libres)
    c.obs(f"Quedaban {libres} cupos y se pidieron {libres + 1}: HTTP {codigo} «{mensaje(r)}»; "
          f"reservas {antes} → {total_reservas()}; cupos {libres} → {cupos(exp)[fecha]}.")


def pi_05(c: Caso):
    if "reserva" not in ESTADO:
        raise Bloqueado("PI-01 no creó la reserva")
    exp, fecha, capacidad = ESTADO["exp"], ESTADO["fecha"], ESTADO["capacidad"]
    base = {"experiencia_id": exp, "fecha": fecha, "personas": 1, "metodo_pago": "transferencia", "correo": VALENTINA}
    antes = total_reservas()
    variantes = [
        ("fecha pasada (2020-01-01)", {"fecha": "2020-01-01"}, 422, "Esa fecha ya pasó. Elige otra"),
        ("sin método de pago en experiencia con precio", {"metodo_pago": None}, 422, "Elige cómo vas a pagar"),
        ("personas = 0", {"personas": 0}, 422, "personas"),
        (f"personas = capacidad + 1 ({capacidad + 1})", {"personas": capacidad + 1}, 422, f"Esta experiencia admite hasta {capacidad} personas"),
        ("2 noches en una experiencia que no es hospedaje", {"noches": 2}, 422, "Esta experiencia se reserva por un solo día"),
        ("correo con formato inválido", {"correo": "no-es-un-correo"}, 422, "correo"),
        ("experiencia inexistente (id 999999)", {"experiencia_id": 999999}, 404, "Esta experiencia no está disponible para reservar"),
    ]
    detalles = []
    for nombre, cambio, codigo_esperado, texto in variantes:
        codigo, r = c.api("POST", "/reservas", {**base, **cambio}, como=VALENTINA, nota=nombre)
        ok = codigo == codigo_esperado and texto in mensaje(r)
        c.ver(f"{nombre}: HTTP {codigo_esperado} con «{texto}»", ok)
        detalles.append(f"{nombre} → {codigo}")
    c.ver("Ninguna variante crea reservas", total_reservas() == antes)
    c.obs("; ".join(detalles) + f"; reservas en BD {antes} → {total_reservas()}.")


def pi_06(c: Caso):
    if "reserva" not in ESTADO:
        raise Bloqueado("PI-01 no creó la reserva")
    exp, fecha, rid = ESTADO["exp"], ESTADO["fecha"], ESTADO["reserva"]
    cuerpo = {"experiencia_id": exp, "fecha": fecha, "personas": 1, "metodo_pago": "transferencia", "correo": ROSA}
    antes = total_reservas()
    c1, r1 = c.api("POST", "/reservas", cuerpo, nota="sin token")
    c2, r2 = c.api("POST", "/reservas", cuerpo, como=ROSA, nota="la anfitriona reserva su propia experiencia")
    c3, r3 = c.api("PATCH", f"/reservas/{rid}/confirmar", como=VALENTINA, nota="una visitante intenta confirmar")
    c4, r4 = c.api("PATCH", f"/reservas/{rid}/confirmar", como=JUAN_CARLOS, nota="otro anfitrión intenta confirmar")
    estado = uno(f"SELECT estado FROM reservas WHERE id = {rid}")
    c.ver("Sin sesión: HTTP 401", c1 == 401)
    c.ver("Reserva propia: HTTP 403 «No puedes reservar tu propia experiencia»", c2 == 403 and mensaje(r2) == "No puedes reservar tu propia experiencia")
    c.ver("Visitante no puede confirmar: HTTP 403", c3 == 403)
    c.ver("Anfitrión ajeno no ve la reserva: HTTP 404", c4 == 404)
    c.ver("No se crean reservas", total_reservas() == antes)
    c.ver("La reserva de PI-01 sigue pendiente", estado == "pendiente")
    c.obs(f"Sin sesión → {c1}; propia → {c2} «{mensaje(r2)}»; visitante confirma → {c3}; otro anfitrión → {c4}; "
          f"reserva #{rid} sigue «{estado}».")


# --- Flujo B: gestionar y pagar la reserva ------------------------------------------------------


def pi_07(c: Caso):
    if "reserva" not in ESTADO:
        raise Bloqueado("PI-01 no creó la reserva")
    rid = ESTADO["reserva"]
    codigo, r = c.api("PATCH", f"/reservas/{rid}/confirmar", como=ROSA)
    aviso = esperar_correo(VALENTINA, "¡Tu reserva está confirmada!")
    codigo2, r2 = c.api("PATCH", f"/reservas/{rid}/confirmar", como=ROSA, nota="segunda confirmación")
    estado = c.bd("Estado guardado", f"SELECT estado FROM reservas WHERE id = {rid}")[0][0]
    c.ver("HTTP 200 y estado confirmada", codigo == 200 and r.get("estado") == "confirmada")
    c.ver("Correo de confirmación a la visitante", aviso)
    c.ver("Segunda confirmación: HTTP 409 «Esta reserva ya estaba confirmada»", codigo2 == 409 and mensaje(r2) == "Esta reserva ya estaba confirmada")
    c.ver("En la base queda confirmada", estado == "confirmada")
    c.obs(f"Confirmar → {codigo} «{r.get('estado')}»; correo {'sí' if aviso else 'no'}; repetir → {codigo2} «{mensaje(r2)}»; BD: {estado}.")


def pi_08(c: Caso):
    filas = psql(f"SELECT r.id, r.fecha, r.personas, r.experiencia_id FROM reservas r JOIN experiencias e ON e.id = r.experiencia_id "
                 f"WHERE e.titulo = {sql_texto(COCINA)} AND r.estado = 'pendiente' ORDER BY r.id LIMIT 1")
    if not filas:
        raise Bloqueado("No hay una solicitud pendiente en la cocina de fogón")
    rid, fecha, personas, exp = int(filas[0][0]), filas[0][1], int(filas[0][2]), int(filas[0][3])
    antes = cupos(exp).get(fecha)
    codigo, r = c.api("PATCH", f"/reservas/{rid}/rechazar", como=ROSA)
    despues = cupos(exp).get(fecha)
    aviso = esperar_correo(CORREO_SEBASTIAN, "Tu solicitud para")
    codigo2, r2 = c.api("PATCH", f"/reservas/{rid}/rechazar", como=ROSA, nota="segundo rechazo")
    c.ver("HTTP 200 y estado rechazada", codigo == 200 and r.get("estado") == "rechazada")
    c.ver(f"Cupos del día liberados (+{personas})", antes is not None and despues == antes + personas)
    c.ver("Correo de rechazo al visitante", aviso)
    c.ver("Segundo rechazo: HTTP 409 «Esta reserva fue rechazada»", codigo2 == 409 and mensaje(r2) == "Esta reserva fue rechazada")
    c.obs(f"Reserva #{rid} ({personas} personas, {fecha}): rechazar → {codigo}; cupos {antes} → {despues}; "
          f"correo {'sí' if aviso else 'no'}; repetir → {codigo2} «{mensaje(r2)}».")


def esperar_pago(c: Caso, pago_id: int, como: str, segundos: float = 10) -> dict:
    limite = time.time() + segundos
    while True:
        codigo, pago = http("GET", f"{WEB}/api/pagos/{pago_id}", token=c.token(como))[:2]
        if pago.get("estado") != "pendiente" or time.time() > limite:
            c.pasos.append({"peticion": f"GET /api/pagos/{pago_id} (hasta que se resuelve)", "usuario": como, "codigo": codigo, "respuesta": pago})
            return pago
        time.sleep(0.5)


def pi_09(c: Caso):
    if "reserva" not in ESTADO:
        raise Bloqueado("PI-01 no creó la reserva")
    rid = ESTADO["reserva"]
    if uno(f"SELECT estado FROM reservas WHERE id = {rid}") != "confirmada":
        raise Bloqueado("La reserva de PI-01 no está confirmada (depende de PI-07)")
    codigo, p = c.api("POST", "/pagos", {"reserva_id": rid}, como=VALENTINA)
    if codigo != 201:
        c.ver("HTTP 201 al iniciar el pago", False)
        c.obs(f"Iniciar pago → {codigo} «{mensaje(p)}».")
        return
    codigo2, _ = c.api("POST", f"/pagos/{p['id']}/simular", {"aprobar": True}, como=VALENTINA)
    pago = esperar_pago(c, p["id"], VALENTINA)
    fila = c.bd("Reserva y pago", f"SELECT r.estado, r.metodo_pago, p.estado FROM reservas r JOIN pagos p ON p.reserva_id = r.id WHERE p.id = {p['id']}")
    aviso = esperar_correo(VALENTINA, "Pago recibido:")
    c.ver("HTTP 201 y URL de la pasarela simulada", p["url_pago"].endswith(f"/pagos/{p['id']}/simulado"))
    c.ver("Simular aprobado: HTTP 200", codigo2 == 200)
    c.ver("El webhook deja el pago aprobado", pago.get("estado") == "aprobado")
    c.ver("Reserva pagada con método en_linea", fila and fila[0][0] == "pagada" and fila[0][1] == "en_linea")
    c.ver("Correo «Pago recibido» a la visitante", aviso)
    c.obs(f"Pago #{p['id']} → {pago.get('estado')}; BD: reserva {fila[0][0]}, método {fila[0][1]}, pago {fila[0][2]}; "
          f"correo {'sí' if aviso else 'no'}.")


def reserva_de(titulo: str, correo: str, estado: str) -> tuple[int, float]:
    filas = psql(f"SELECT r.id, r.total FROM reservas r JOIN experiencias e ON e.id = r.experiencia_id JOIN usuarios u ON u.id = r.visitante_id "
                 f"WHERE e.titulo = {sql_texto(titulo)} AND u.correo = {sql_texto(correo)} AND r.estado = {sql_texto(estado)} ORDER BY r.id LIMIT 1")
    if not filas:
        raise Bloqueado(f"No hay una reserva «{estado}» de {correo} en «{titulo}»")
    return int(filas[0][0]), float(filas[0][1])


def pi_10(c: Caso):
    rid, _ = reserva_de(CABALGATA, CAMILA, "confirmada")
    correos_antes = contar_correos(CAMILA, "Pago recibido:")
    codigo, p = c.api("POST", "/pagos", {"reserva_id": rid}, como=CAMILA)
    c.ver("HTTP 201 al iniciar el pago", codigo == 201)
    if codigo != 201:
        c.obs(f"Iniciar pago → {codigo} «{mensaje(p)}».")
        return
    c.api("POST", f"/pagos/{p['id']}/simular", {"aprobar": False}, como=CAMILA)
    pago = esperar_pago(c, p["id"], CAMILA)
    time.sleep(2)
    estado = c.bd("Estado de la reserva", f"SELECT estado FROM reservas WHERE id = {rid}")[0][0]
    nuevos = contar_correos(CAMILA, "Pago recibido:") - correos_antes
    c.ver("El webhook deja el pago rechazado", pago.get("estado") == "rechazado")
    c.ver("La reserva sigue confirmada", estado == "confirmada")
    c.ver("No se envía correo de pago", nuevos == 0)
    ESTADO["reserva_camila"] = rid
    c.obs(f"Reserva #{rid}: pago #{p['id']} → {pago.get('estado')}; reserva sigue «{estado}»; correos de pago nuevos: {nuevos}.")


def pi_11(c: Caso):
    rid, total = reserva_de(CABALGATA, CAMILA, "confirmada")
    codigo, p = c.api("POST", "/pagos", {"reserva_id": rid}, como=CAMILA)
    if codigo != 201:
        raise Bloqueado(f"No se pudo crear el pago a falsificar (HTTP {codigo})")
    aviso = json.dumps({"pago_id": p["id"], "estado": "aprobado", "id_transaccion": "falso-s13", "monto": str(total)}).encode()
    c1, r1 = c.api("POST", "/pagos/webhook", crudo=aviso, cabeceras={"X-Firma-Simulada": "0" * 64}, nota="firma inventada")
    c2, r2 = c.api("POST", "/pagos/webhook", crudo=aviso, nota="sin cabecera de firma")
    pago = http("GET", f"{WEB}/api/pagos/{p['id']}", token=c.token(CAMILA))[1]
    estado = c.bd("Reserva tras los avisos falsos", f"SELECT r.estado, p.estado FROM reservas r JOIN pagos p ON p.reserva_id = r.id WHERE p.id = {p['id']}")[0]
    c.ver("Firma inventada: HTTP 401 «Firma inválida»", c1 == 401 and mensaje(r1) == "Firma inválida")
    c.ver("Sin firma: HTTP 401", c2 == 401)
    c.ver("El pago sigue pendiente", pago.get("estado") == "pendiente" and estado[1] == "pendiente")
    c.ver("La reserva sigue confirmada", estado[0] == "confirmada")
    c.obs(f"Aviso «aprobado» falso para el pago #{p['id']}: firma inventada → {c1}, sin firma → {c2}; "
          f"BD: reserva {estado[0]}, pago {estado[1]}.")


def pi_12(c: Caso):
    pendiente, _ = reserva_de(PALAFITO, CAMILA, "pendiente")
    gratuita, _ = reserva_de(HUERTA, DIEGO, "confirmada")
    ajena = ESTADO.get("reserva_camila") or reserva_de(CABALGATA, CAMILA, "confirmada")[0]
    antes = int(uno("SELECT count(*) FROM pagos"))
    c1, r1 = c.api("POST", "/pagos", {"reserva_id": pendiente}, como=CAMILA, nota="reserva aún pendiente")
    c2, r2 = c.api("POST", "/pagos", {"reserva_id": gratuita}, como=DIEGO, nota="reserva gratuita")
    c3, r3 = c.api("POST", "/pagos", {"reserva_id": ajena}, como=VALENTINA, nota="reserva de otra persona")
    despues = int(uno("SELECT count(*) FROM pagos"))
    c.ver("Pendiente: HTTP 409", c1 == 409)
    c.ver("Gratuita: HTTP 409 «Esta reserva es gratuita: no hay nada que pagar»", c2 == 409 and mensaje(r2) == "Esta reserva es gratuita: no hay nada que pagar")
    c.ver("Ajena: HTTP 404", c3 == 404)
    c.ver("No se crean pagos", despues == antes)
    c.obs(f"Pendiente → {c1} «{mensaje(r1)}»; gratuita → {c2}; ajena → {c3}; pagos en BD {antes} → {despues}.")


def pi_13(c: Caso):
    if "reserva" not in ESTADO:
        raise Bloqueado("PI-01 no creó la reserva")
    rid, exp, fecha = ESTADO["reserva"], ESTADO["exp"], ESTADO["fecha"]
    antes = cupos(exp)[fecha]
    codigo, r = c.api("PATCH", f"/reservas/{rid}/cancelar", como=VALENTINA)
    despues = cupos(exp)[fecha]
    codigo2, r2 = c.api("PATCH", f"/reservas/{rid}/cancelar", como=VALENTINA, nota="segunda cancelación")
    codigo3, r3 = c.api("PATCH", f"/reservas/{rid}/confirmar", como=ROSA, nota="la anfitriona intenta confirmarla")
    c.ver("HTTP 200 y estado cancelada", codigo == 200 and r.get("estado") == "cancelada")
    c.ver("Cupos del día devueltos (+2)", despues == antes + 2)
    c.ver("Segunda cancelación: HTTP 409 «Esta reserva ya estaba cancelada»", codigo2 == 409 and mensaje(r2) == "Esta reserva ya estaba cancelada")
    c.ver("No se puede confirmar una cancelada: HTTP 409", codigo3 == 409)
    c.obs(f"Cancelar → {codigo} «{r.get('estado')}»; cupos {antes} → {despues}; repetir → {codigo2}; confirmar → {codigo3} «{mensaje(r3)}».")


# --- Cuentas y regresión ------------------------------------------------------------------------


def pi_14(c: Caso):
    nuevo = f"prueba.s13.{int(time.time())}@example.com"
    variantes = [
        ("correo ya registrado", {"correo": CAMILA, "contrasena": "Prueba2026", "nombre": "Prueba"}, 409, "Este correo ya está registrado"),
        ("contraseña sin números", {"correo": nuevo, "contrasena": "solamenteletras", "nombre": "Prueba"}, 422, "letras y números"),
        ("contraseña de 7 caracteres", {"correo": nuevo, "contrasena": "abc1234", "nombre": "Prueba"}, 422, "contrasena"),
        ("visitante sin nombre", {"correo": nuevo, "contrasena": "Prueba2026"}, 422, "Ingresa tu nombre"),
        ("sin correo ni teléfono", {"contrasena": "Prueba2026", "nombre": "Prueba"}, 422, "Debes indicar un correo o un teléfono"),
        ("intento de registrarse como admin", {"correo": nuevo, "contrasena": "Prueba2026", "nombre": "Prueba", "rol": "admin"}, 422, "rol"),
    ]
    rechazadas = []
    for nombre, cuerpo, esperado, texto in variantes:
        codigo, r = c.api("POST", "/auth/registro", cuerpo, nota=nombre)
        ok = codigo == esperado and texto in mensaje(r)
        c.ver(f"{nombre}: HTTP {esperado} con «{texto}»", ok)
        rechazadas.append(f"{nombre} → {codigo}")
    c.ver("Los intentos fallidos no crean la cuenta", uno(f"SELECT count(*) FROM usuarios WHERE correo = {sql_texto(nuevo)}") == "0")
    codigo, r = c.api("POST", "/auth/registro", {"correo": nuevo, "contrasena": "Prueba2026", "nombre": "Prueba Semana 13"}, nota="registro válido")
    codigo2, t = c.api("POST", "/auth/login", {"identificador": nuevo.upper(), "contrasena": "Prueba2026"}, nota="login con el correo en mayúsculas")
    yo = http("GET", f"{WEB}/api/auth/me", token=t.get("access_token"))[1] if codigo2 == 200 else {}
    filas = c.bd("Cuenta creada", f"SELECT rol, nombre, contrasena_hash LIKE '$2%' FROM usuarios WHERE correo = {sql_texto(nuevo)}")
    c.ver("Registro válido: HTTP 201 como visitante", codigo == 201 and r.get("rol") == "visitante")
    c.ver("Inicia sesión y /auth/me devuelve la cuenta", codigo2 == 200 and yo.get("correo") == nuevo)
    c.ver("Una fila con la contraseña guardada como hash bcrypt", filas and filas[0][2] == "t")
    c.obs("; ".join(rechazadas) + f"; registro válido → {codigo}; login → {codigo2}; "
          f"BD: {filas[0][:2] if filas else '—'}, hash bcrypt {'sí' if filas and filas[0][2] == 't' else 'no'}.")


def pi_15(c: Caso):
    c1, html, tipo1 = c.web("/")
    c2, html2, tipo2 = c.web("/mis-reservas")
    c3, salud = c.api("GET", "/health")
    c4, _, _ = c.web("/api/docs")
    codigo, pagina = c.api("GET", "/experiencias?localidad=Curarrehue")
    items = pagina.get("items", []) if isinstance(pagina, dict) else []
    c.ver("Inicio servido por nginx (HTML de la SPA)", c1 == 200 and "text/html" in tipo1 and 'id="root"' in html)
    c.ver("Ruta interna /mis-reservas devuelve la SPA (no 404)", c2 == 200 and 'id="root"' in html2)
    c.ver("/api/health a través del proxy: base conectada", c3 == 200 and salud == {"status": "ok", "base_de_datos": "conectada"})
    c.ver("Swagger accesible en /api/docs", c4 == 200)
    c.ver("Filtro por localidad: solo Curarrehue", codigo == 200 and items and all(x["localidad"] == "Curarrehue" for x in items))
    c.obs(f"/ → {c1}; /mis-reservas → {c2}; /api/health → {c3} {salud}; /api/docs → {c4}; "
          f"filtro Curarrehue → {len(items)} experiencias, todas de Curarrehue: {all(x['localidad'] == 'Curarrehue' for x in items)}.")


# --- Flujo C: personalizar el emprendimiento y publicar la oferta -------------------------------

PERFIL_LICAN_RAY = {
    "nombre": LICAN_RAY, "telefono_contacto": "+56 9 5550 1406", "direccion": "Calle Urrutia 455, Lican Ray", "localidad": "Lican Ray",
    "descripcion": "Cabañas de madera nativa a orillas del lago Calafquén, con tinaja caliente y muelle propio.",
    "historia": "La familia Paillalef recibe visitantes desde 1998.\nHoy la tercera generación mantiene las cabañas y guía los paseos por el lago.",
    "redes": {"instagram": "https://www.instagram.com/cabanas.licanray/", "facebook": "@CabanasLicanRay",
              "whatsapp": "+56 9 5550 1406", "sitio_web": "cabanaslicanray.cl"},
}
REDES_NORMALIZADAS = {"instagram": "cabanas.licanray", "facebook": "CabanasLicanRay",
                      "whatsapp": "+56955501406", "sitio_web": "https://cabanaslicanray.cl"}
PERSONALIZACION_LICAN_RAY = {
    "color_primario": "#1F6F8B", "color_secundario": "#E0A458",
    "relato_comunidad": "Somos parte de la comunidad lafkenche del Calafquén: el lago marca nuestras estaciones y nuestras fiestas.",
    "bloques": {
        "gastronomia": {"activo": True, "contenido": "Desayuno con kuchen de murta y pan amasado en horno de barro."},
        "festividades": {"activo": False, "contenido": "Fiesta costumbrista de Lican Ray, cada febrero."},
        "normas_visita": {"activo": True, "contenido": "Silencio desde las 23:00 y sin fogatas fuera del quincho."},
    },
}


def huella_emprendimiento(emp: int) -> str:
    """md5 de la fila completa (incluye fecha_actualizacion): cambia con cualquier modificación."""
    return uno(f"SELECT md5(e::text) FROM emprendimientos e WHERE id = {emp}")


def pi_19(c: Caso):
    emp = emprendimiento_de(LUIS, LICAN_RAY)
    ESTADO["emp_luis"] = emp
    _, mios = c.api("GET", "/emprendimientos/mios", como=LUIS)
    antes = uno(f"SELECT fecha_actualizacion FROM emprendimientos WHERE id = {emp}")
    codigo, r = c.api("PUT", f"/emprendimientos/{emp}", PERFIL_LICAN_RAY, como=LUIS)
    c.ver("Luis ve su emprendimiento en «Mis emprendimientos»", any(e["id"] == emp for e in mios))
    c.ver("HTTP 200 al guardar el perfil", codigo == 200)
    if codigo != 200:
        c.obs(f"Guardar perfil → {codigo} «{mensaje(r)}».")
        return
    codigo2, publico = c.api("GET", f"/emprendimientos/{emp}", nota="página pública, sin sesión")
    c3, html, tipo = c.web(f"/emprendimientos/{emp}")
    fila = c.bd("Perfil guardado", f"SELECT telefono_contacto, redes->>'instagram', redes->>'sitio_web', "
                                   f"position(E'\\n' in historia) > 0, fecha_actualizacion > {sql_texto(antes)}::timestamptz "
                                   f"FROM emprendimientos WHERE id = {emp}")[0]
    c.ver("Teléfono y redes normalizados (@usuario/URL → usuario; sitio web con https://)",
          r["telefono_contacto"] == "+56955501406" and r["redes"] == REDES_NORMALIZADAS)
    c.ver("La historia conserva el salto de línea", r["historia"] == PERFIL_LICAN_RAY["historia"] and fila[3] == "t")
    c.ver("Ficha pública sin sesión: HTTP 200 con la descripción y las redes nuevas",
          codigo2 == 200 and publico["descripcion"] == PERFIL_LICAN_RAY["descripcion"] and publico["redes"] == REDES_NORMALIZADAS)
    c.ver("La ruta /emprendimientos/{id} de la SPA responde (no 404)", c3 == 200 and 'id="root"' in html)
    c.ver("Fila actualizada en la BD (redes y fecha de actualización)",
          fila[0] == "+56955501406" and fila[1] == "cabanas.licanray" and fila[2] == "https://cabanaslicanray.cl" and fila[4] == "t")
    c.obs(f"Emprendimiento #{emp}: guardar → {codigo}; redes guardadas {r['redes']}; ficha pública → {codigo2}; "
          f"SPA /emprendimientos/{emp} → {c3}; BD: teléfono {fila[0]}, instagram {fila[1]}, sitio {fila[2]}.")


def pi_20(c: Caso):
    emp = ESTADO.get("emp_luis") or emprendimiento_de(LUIS, LICAN_RAY)
    portada_demo = uno(f"SELECT portada_url FROM emprendimientos WHERE id = {emp}")
    codigo, r = c.api("PUT", f"/emprendimientos/{emp}/personalizacion", PERSONALIZACION_LICAN_RAY, como=LUIS)
    c.ver("Personalización: HTTP 200", codigo == 200)
    if codigo != 200:
        c.obs(f"Personalizar → {codigo} «{mensaje(r)}».")
        return
    bloques = r["bloques"]
    c.ver("Colores guardados en minúsculas (#1f6f8b / #e0a458)", r["color_primario"] == "#1f6f8b" and r["color_secundario"] == "#e0a458")
    c.ver("Bloques: gastronomía y normas activos; festividades inactivo pero conserva su texto",
          bloques["gastronomia"]["activo"] and bloques["normas_visita"]["activo"] and not bloques["festividades"]["activo"]
          and bloques["festividades"]["contenido"] == PERSONALIZACION_LICAN_RAY["bloques"]["festividades"]["contenido"])

    portada1 = png(1800, 600, (31, 111, 139))
    c1, r1 = c.subir("PUT", f"/emprendimientos/{emp}/portada", "portada", "portada.png", portada1, "image/png", como=LUIS)
    url1 = r1.get("portada_url") if c1 == 200 else None
    d1, bytes1, tipo1 = descargar(f"/api{url1}") if url1 else (0, b"", "")
    d_demo = descargar(f"/api{portada_demo}")[0] if portada_demo else 404
    perfil = png(400, 400, (224, 164, 88))
    c2, r2 = c.subir("PUT", f"/emprendimientos/{emp}/foto", "foto", "perfil.png", perfil, "image/png", como=LUIS)
    d2 = descargar(f"/api{r2['foto_url']}")[0] if c2 == 200 and r2.get("foto_url") else 0
    c3, r3 = c.subir("PUT", f"/emprendimientos/{emp}/portada", "portada", "portada2.png", png(1800, 600, (71, 112, 46)), "image/png",
                     como=LUIS, nota="reemplazar la portada")
    url2 = r3.get("portada_url") if c3 == 200 else None
    d_url1 = descargar(f"/api{url1}")[0] if url1 else 0
    c4, r4 = c.api("DELETE", f"/emprendimientos/{emp}/portada", como=LUIS, nota="quitar la portada")
    d_url2 = descargar(f"/api{url2}")[0] if url2 else 0
    codigo5, publico = c.api("GET", f"/emprendimientos/{emp}", nota="página pública, sin sesión")
    fila = c.bd("Personalización guardada", f"SELECT color_primario, color_secundario, bloques->'festividades'->>'activo', "
                                            f"portada_url IS NULL, foto_perfil FROM emprendimientos WHERE id = {emp}")[0]
    c.ver("Portada subida: HTTP 200 y servida por nginx en /api/uploads como image/png, idéntica a la enviada",
          c1 == 200 and url1 and url1.startswith("/uploads/emprendimientos/") and d1 == 200 and "image/png" in tipo1 and bytes1 == portada1)
    c.ver("La portada anterior (de datos_demo) se borra del disco: HTTP 404", d_demo == 404)
    c.ver("Foto de perfil: HTTP 200 y servida (200)", c2 == 200 and d2 == 200)
    c.ver("Reemplazar la portada: nueva URL y la anterior da 404", c3 == 200 and url2 and url2 != url1 and d_url1 == 404)
    c.ver("Quitar la portada: portada_url null y el archivo da 404", c4 == 200 and r4.get("portada_url") is None and d_url2 == 404)
    c.ver("Ficha pública y BD con colores, bloques y sin portada",
          codigo5 == 200 and publico["color_primario"] == "#1f6f8b" and publico["relato_comunidad"] == PERSONALIZACION_LICAN_RAY["relato_comunidad"]
          and fila[0] == "#1f6f8b" and fila[1] == "#e0a458" and fila[2] == "false" and fila[3] == "t")
    c.obs(f"Personalizar → {codigo} (colores {r['color_primario']}/{r['color_secundario']}); portada → {c1}, servida {d1} {tipo1}, "
          f"bytes idénticos: {bytes1 == portada1}; portada de datos_demo tras reemplazarla → {d_demo}; foto de perfil → {c2}, servida {d2}; "
          f"reemplazo → {c3}, la anterior → {d_url1}; quitar → {c4}, archivo → {d_url2}; "
          f"BD: {fila[0]}/{fila[1]}, festividades activo={fila[2]}, sin portada: {fila[3] == 't'}.")


def pi_21(c: Caso):
    emp = ESTADO.get("emp_luis") or emprendimiento_de(LUIS, LICAN_RAY)
    huella, archivos = huella_emprendimiento(emp), archivos_en_disco("emprendimientos")
    base = PERSONALIZACION_LICAN_RAY
    bloques_mal = {**base["bloques"], "gastronomia": {"activo": True, "contenido": "  "}}
    variantes = [
        ("color con nombre («rojo»)", "PUT", f"/emprendimientos/{emp}/personalizacion", {**base, "color_primario": "rojo"}, LUIS, 422, "El color debe tener el formato #rrggbb"),
        ("color con código CSS inyectado", "PUT", f"/emprendimientos/{emp}/personalizacion", {**base, "color_secundario": "#fff;background:url(x)"}, LUIS, 422, "#rrggbb"),
        ("bloque activo sin contenido", "PUT", f"/emprendimientos/{emp}/personalizacion", {**base, "bloques": bloques_mal}, LUIS, 422, "Escribe el contenido o desactiva este bloque"),
        ("campo no permitido («fuente»)", "PUT", f"/emprendimientos/{emp}/personalizacion", {**base, "fuente": "Comic Sans"}, LUIS, 422, "fuente"),
        ("teléfono de 3 dígitos", "PUT", f"/emprendimientos/{emp}", {**PERFIL_LICAN_RAY, "telefono_contacto": "123"}, LUIS, 422, "El teléfono debe tener entre 8 y 15 dígitos"),
        ("sitio web «javascript:alert(1)»", "PUT", f"/emprendimientos/{emp}", {**PERFIL_LICAN_RAY, "redes": {"sitio_web": "javascript:alert(1)"}}, LUIS, 422, "La dirección del sitio web no es válida"),
        ("usuario de Instagram con espacios", "PUT", f"/emprendimientos/{emp}", {**PERFIL_LICAN_RAY, "redes": {"instagram": "cabañas lican ray"}}, LUIS, 422, "Usuario de Instagram no válido"),
        ("nombre en blanco", "PUT", f"/emprendimientos/{emp}", {**PERFIL_LICAN_RAY, "nombre": "   "}, LUIS, 422, "Este campo es obligatorio"),
        ("otro anfitrión (Rosa) personaliza", "PUT", f"/emprendimientos/{emp}/personalizacion", base, ROSA, 403, "Solo el dueño puede modificar este emprendimiento"),
        ("otro anfitrión (Rosa) edita el perfil", "PUT", f"/emprendimientos/{emp}", PERFIL_LICAN_RAY, ROSA, 403, "Solo el dueño puede modificar este emprendimiento"),
        ("una visitante (Valentina) personaliza", "PUT", f"/emprendimientos/{emp}/personalizacion", base, VALENTINA, 403, ""),
        ("sin sesión", "PUT", f"/emprendimientos/{emp}/personalizacion", base, None, 401, ""),
        ("emprendimiento inexistente (999999)", "PUT", "/emprendimientos/999999/personalizacion", base, LUIS, 404, "Emprendimiento no encontrado"),
        ("ficha pública inexistente (999999)", "GET", "/emprendimientos/999999", None, None, 404, "Emprendimiento no encontrado"),
    ]
    detalles = []
    for nombre, metodo, ruta, cuerpo, como, esperado, texto in variantes:
        codigo, r = c.api(metodo, ruta, cuerpo, como=como, nota=nombre)
        c.ver(f"{nombre}: HTTP {esperado}" + (f" con «{texto}»" if texto else ""), codigo == esperado and texto in mensaje(r))
        detalles.append(f"{nombre} → {codigo}")
    archivos_mal = [
        ("portada que es texto con extensión .jpg", "portada", "portada.jpg", b"esto no es una imagen", "image/jpeg", LUIS, 415, "La foto debe ser JPG, PNG o WebP"),
        ("foto de perfil de 5,5 MB (límite 5 MB)", "foto", "grande.png", b"\x89PNG\r\n\x1a\n" + bytes(5_500_000), "image/png", LUIS, 413, "La foto no puede superar los 5 MB"),
        ("otro anfitrión (Rosa) sube la portada", "portada", "portada.png", png(300, 100, (200, 0, 0)), "image/png", ROSA, 403, "Solo el dueño puede modificar este emprendimiento"),
    ]
    for nombre, campo, archivo, contenido, tipo, como, esperado, texto in archivos_mal:
        ruta = f"/emprendimientos/{emp}/{'portada' if campo == 'portada' else 'foto'}"
        codigo, r = c.subir("PUT", ruta, campo, archivo, contenido, tipo, como=como, nota=nombre)
        c.ver(f"{nombre}: HTTP {esperado} con «{texto}»", codigo == esperado and texto in mensaje(r))
        detalles.append(f"{nombre} → {codigo}")
    huella_despues, archivos_despues = huella_emprendimiento(emp), archivos_en_disco("emprendimientos")
    c.ver("El emprendimiento queda intacto (misma huella md5 de la fila)", huella_despues == huella)
    c.ver("No quedan archivos nuevos en uploads/emprendimientos", archivos_despues == archivos)
    c.obs("; ".join(detalles) + f"; fila sin cambios: {huella_despues == huella}; archivos {archivos} → {archivos_despues}.")


def cuerpo_paseo(emp: int, **cambios) -> dict:
    return {"emprendimiento_id": emp, "tipo": "acuatica", "titulo": PASEO,
            "descripcion": "Recorrido de dos horas en bote a remo por la ribera norte del lago, con parada en la playa de Coñaripe.",
            "precio_por_persona": 15000, "capacidad_maxima": 6, "localidad": "Lican Ray",
            "latitud": -39.4906, "longitud": -72.1597, **cambios}


def pi_22(c: Caso):
    emp = ESTADO.get("emp_luis") or emprendimiento_de(LUIS, LICAN_RAY)
    antes = int(uno("SELECT count(*) FROM experiencias"))
    codigo, r = c.api("POST", "/experiencias", cuerpo_paseo(emp), como=LUIS)
    c.ver("HTTP 201, estado activo y sin fotos", codigo == 201 and r.get("estado") == "activo" and r.get("fotos") == [])
    if codigo != 201:
        c.obs(f"Publicar → {codigo} «{mensaje(r)}».")
        return
    exp = r["id"]
    ESTADO.update(paseo=exp, emp_luis=emp)
    dias = [{"fecha": dia(3), "cupos": 6}, {"fecha": dia(4), "cupos": 6}, {"fecha": dia(5), "cupos": 4}]
    c2, r2 = c.api("PUT", f"/experiencias/{exp}/disponibilidad", {"dias": dias}, como=LUIS)
    _, mias = c.api("GET", "/experiencias/mias", como=LUIS)
    _, catalogo = c.api("GET", "/experiencias?localidad=lican%20ray&por_pagina=50", nota="búsqueda en minúsculas")
    c3, detalle = c.api("GET", f"/experiencias/{exp}", nota="ficha pública, sin sesión")
    publico = cupos(exp)
    fila = c.bd("Experiencia publicada", f"SELECT e.estado, e.emprendimiento_id, e.capacidad_maxima, count(d.id) "
                                         f"FROM experiencias e LEFT JOIN disponibilidad_experiencia d ON d.experiencia_id = e.id "
                                         f"WHERE e.id = {exp} GROUP BY e.id")[0]
    propia = next((x for x in mias if x["id"] == exp), None)
    c.ver("Disponibilidad guardada: HTTP 200 con 3 días", c2 == 200 and len(r2) == 3)
    c.ver("Aparece en «Mis experiencias» sin reservas pendientes", propia is not None and propia["reservas_pendientes"] == 0)
    c.ver("Aparece en el catálogo público al buscar «lican ray»", any(x["id"] == exp for x in catalogo.get("items", [])))
    c.ver("Ficha pública: HTTP 200 con el emprendimiento y las coordenadas del mapa",
          c3 == 200 and detalle["emprendimiento"]["nombre"] == LICAN_RAY and detalle["latitud"] == -39.4906)
    c.ver("El calendario público muestra los 3 días con sus cupos", publico == {d["fecha"]: d["cupos"] for d in dias})
    c.ver("Una experiencia más en la BD, activa, del emprendimiento de Luis, con 3 días abiertos",
          int(uno("SELECT count(*) FROM experiencias")) == antes + 1 and fila == ["activo", str(emp), "6", "3"])
    c.obs(f"Experiencia #{exp} «{PASEO}» → {codigo} activa; disponibilidad → {c2} {publico}; en catálogo: "
          f"{any(x['id'] == exp for x in catalogo.get('items', []))}; ficha pública → {c3}; BD: {fila}.")


def pi_23(c: Caso):
    if "paseo" not in ESTADO:
        raise Bloqueado("PI-22 no publicó la experiencia")
    emp, exp = ESTADO["emp_luis"], ESTADO["paseo"]
    emp_rosa = emprendimiento_de(ROSA)
    antes, calendario = int(uno("SELECT count(*) FROM experiencias")), cupos(exp)
    variantes = [
        ("título en blanco", cuerpo_paseo(emp, titulo="   "), LUIS, 422, "Este campo es obligatorio"),
        ("precio negativo", cuerpo_paseo(emp, precio_por_persona=-1), LUIS, 422, "precio_por_persona"),
        ("capacidad 0", cuerpo_paseo(emp, capacidad_maxima=0), LUIS, 422, "capacidad_maxima"),
        ("solo latitud, sin longitud", cuerpo_paseo(emp, longitud=None), LUIS, 422, "Indica latitud y longitud, o deja ambas vacías"),
        ("latitud fuera de rango (95)", cuerpo_paseo(emp, latitud=95), LUIS, 422, "latitud"),
        ("tipo inexistente («safari»)", cuerpo_paseo(emp, tipo="safari"), LUIS, 422, "tipo"),
        ("en el emprendimiento de otra anfitriona (Rosa)", cuerpo_paseo(emp_rosa), LUIS, 403, "Solo puedes publicar experiencias en tus emprendimientos"),
        ("una visitante (Valentina) publica", cuerpo_paseo(emp), VALENTINA, 403, ""),
        ("sin sesión", cuerpo_paseo(emp), None, 401, ""),
    ]
    detalles = []
    for nombre, cuerpo, como, esperado, texto in variantes:
        codigo, r = c.api("POST", "/experiencias", cuerpo, como=como, nota=nombre)
        c.ver(f"Publicar con {nombre}: HTTP {esperado}" + (f" con «{texto}»" if texto else ""), codigo == esperado and texto in mensaje(r))
        detalles.append(f"{nombre} → {codigo}")
    calendario_mal = [
        ("cupos mayores que la capacidad (7 > 6)", [{"fecha": dia(3), "cupos": 7}], LUIS, 422, "Los cupos no pueden superar la capacidad máxima (6)"),
        ("fecha pasada (2020-01-01)", [{"fecha": "2020-01-01", "cupos": 2}], LUIS, 422, "Solo puedes abrir días entre hoy y 365 días más adelante"),
        ("fecha repetida", [{"fecha": dia(3), "cupos": 2}, {"fecha": dia(3), "cupos": 3}], LUIS, 422, "Hay fechas repetidas"),
        ("otra anfitriona (Rosa) cambia el calendario", [{"fecha": dia(3), "cupos": 1}], ROSA, 403, "Solo el dueño puede modificar esta experiencia"),
    ]
    for nombre, dias, como, esperado, texto in calendario_mal:
        codigo, r = c.api("PUT", f"/experiencias/{exp}/disponibilidad", {"dias": dias}, como=como, nota=nombre)
        c.ver(f"Disponibilidad con {nombre}: HTTP {esperado} con «{texto}»", codigo == esperado and texto in mensaje(r))
        detalles.append(f"disponibilidad: {nombre} → {codigo}")
    despues = int(uno("SELECT count(*) FROM experiencias"))
    c.ver("No se crean experiencias", despues == antes)
    c.ver("El calendario de la experiencia no cambia", cupos(exp) == calendario)
    c.obs("; ".join(detalles) + f"; experiencias en BD {antes} → {despues}; calendario sin cambios: {cupos(exp) == calendario}.")


def pi_24(c: Caso):
    if "paseo" not in ESTADO:
        raise Bloqueado("PI-22 no publicó la experiencia")
    emp, exp = ESTADO["emp_luis"], ESTADO["paseo"]
    antes = cupos(exp)
    editado = cuerpo_paseo(emp, precio_por_persona=18000, capacidad_maxima=4, estado="activo",
                           descripcion="Recorrido de dos horas y media en bote a remo, ahora con once de pan amasado en la playa.")
    sin_estado = {k: v for k, v in editado.items() if k != "estado"}
    c0, r0 = c.api("PUT", f"/experiencias/{exp}", sin_estado, como=LUIS, nota="PUT sin «estado»: debe exigirlo")
    c1, r1 = c.api("PUT", f"/experiencias/{exp}", editado, como=LUIS)
    recortados = cupos(exp)
    c2, r2 = c.api("PATCH", f"/experiencias/{exp}/estado", {"estado": "pausado"}, como=LUIS)
    _, catalogo_pausada = c.api("GET", "/experiencias?localidad=lican%20ray&por_pagina=50")
    c3, _ = c.api("GET", f"/experiencias/{exp}", nota="ficha pública de una pausada, sin sesión")
    c4, _ = c.api("GET", f"/experiencias/{exp}", como=LUIS, nota="el dueño revisa su experiencia pausada")
    c5, _ = c.api("GET", f"/experiencias/{exp}/disponibilidad", nota="calendario público de una pausada")
    reservas_antes = total_reservas()
    c6, r6 = c.api("POST", "/reservas", {"experiencia_id": exp, "fecha": dia(3), "personas": 1, "metodo_pago": "transferencia",
                                         "correo": VALENTINA}, como=VALENTINA, nota="reservar una experiencia pausada")
    reservas_tras_pausada = total_reservas()
    c7, _ = c.api("PATCH", f"/experiencias/{exp}/estado", {"estado": "activo"}, como=ROSA, nota="otra anfitriona intenta reanudarla")
    c8, r8 = c.api("PATCH", f"/experiencias/{exp}/estado", {"estado": "activo"}, como=LUIS)
    _, catalogo_activa = c.api("GET", "/experiencias?localidad=lican%20ray&por_pagina=50")
    c9, r9 = c.api("POST", "/reservas", {"experiencia_id": exp, "fecha": dia(3), "personas": 1, "metodo_pago": "transferencia",
                                         "correo": VALENTINA}, como=VALENTINA, nota="reservar tras reanudarla: cobra el precio nuevo")
    fila = c.bd("Experiencia editada", f"SELECT precio_por_persona, capacidad_maxima, estado FROM experiencias WHERE id = {exp}")[0]
    en_catalogo = lambda pagina: any(x["id"] == exp for x in pagina.get("items", []))
    esperados = {f: min(n, 4) for f, n in antes.items()}
    c.ver("PUT sin «estado»: HTTP 422 (no reactiva una pausada por omisión)", c0 == 422 and "estado" in mensaje(r0))
    c.ver("Editar: HTTP 200 con precio 18000 y capacidad 4", c1 == 200 and r1.get("precio_por_persona") == 18000 and r1.get("capacidad_maxima") == 4)
    c.ver("Bajar la capacidad recorta los cupos de los días futuros (6 → 4)", recortados == esperados)
    c.ver("Pausar: HTTP 200 y desaparece del catálogo", c2 == 200 and r2.get("estado") == "pausado" and not en_catalogo(catalogo_pausada))
    c.ver("Pausada: ficha y calendario públicos dan 404; el dueño sí la ve (200)", c3 == 404 and c5 == 404 and c4 == 200)
    c.ver("Pausada: reservar da 404 «Esta experiencia no está disponible para reservar» y no crea reserva",
          c6 == 404 and mensaje(r6) == "Esta experiencia no está disponible para reservar" and reservas_tras_pausada == reservas_antes)
    c.ver("Otra anfitriona no puede reanudarla: HTTP 403", c7 == 403)
    c.ver("Reanudar: HTTP 200 y vuelve al catálogo", c8 == 200 and r8.get("estado") == "activo" and en_catalogo(catalogo_activa))
    c.ver("Una reserva nueva cobra el precio editado (18000)", c9 == 201 and float(r9.get("total", 0)) == 18000)
    c.ver("BD: precio 18000, capacidad 4, activa", fila == ["18000.00", "4", "activo"])
    c.obs(f"PUT sin estado → {c0}; editar → {c1}; cupos {antes} → {recortados}; pausar → {c2}, en catálogo: {en_catalogo(catalogo_pausada)}; "
          f"ficha pública → {c3}, dueño → {c4}, calendario → {c5}; reservar pausada → {c6} «{mensaje(r6)}»; Rosa reanuda → {c7}; "
          f"reanudar → {c8}, en catálogo: {en_catalogo(catalogo_activa)}; reserva nueva → {c9} total {r9.get('total')}; BD: {fila}.")


def pi_25(c: Caso):
    if "paseo" not in ESTADO:
        raise Bloqueado("PI-22 no publicó la experiencia")
    exp = ESTADO["paseo"]
    originales = [("apaisada.png", 2400, 1200, (40, 110, 60), (1600, 800)),
                  ("pequena.png", 800, 600, (30, 80, 160), (800, 600)),
                  ("vertical.png", 1200, 1600, (170, 60, 40), (1200, 1600))]
    fotos, detalles, medidas_ok, servidas_ok = [], [], True, True
    for i, (nombre, ancho, alto, color, medida) in enumerate(originales):
        codigo, r = c.subir("POST", f"/experiencias/{exp}/fotos", "foto", nombre, png(ancho, alto, color), "image/png", como=LUIS)
        c.ver(f"{nombre} ({ancho}×{alto}): HTTP 201, URL .webp y orden {i}",
              codigo == 201 and r["url"].startswith("/uploads/experiencias/") and r["url"].endswith(".webp") and r["orden"] == i)
        if codigo != 201:
            detalles.append(f"{nombre} → {codigo} «{mensaje(r)}»")
            continue
        formato, w, h = formato_en_disco(r["url"])
        d, contenido, tipo = descargar(f"/api{r['url']}")
        medidas_ok &= formato == "WEBP" and (w, h) == medida
        servidas_ok &= d == 200 and "image/webp" in tipo and contenido[:4] == b"RIFF" and contenido[8:12] == b"WEBP"
        fotos.append(r["id"])
        detalles.append(f"{nombre} {ancho}×{alto} → {codigo}, guardada {formato} {w}×{h}, servida {d} {tipo}")
    c.ver("Se guardan como WebP con el lado mayor ≤ 1600 px (2400×1200 → 1600×800; las menores no cambian)", medidas_ok)
    c.ver("nginx sirve cada foto en /api/uploads como image/webp", servidas_ok)
    if len(fotos) != 3:
        c.obs("; ".join(detalles) + ".")
        return
    nuevo_orden = list(reversed(fotos))
    c1, r1 = c.api("PUT", f"/experiencias/{exp}/fotos/orden", {"ids": nuevo_orden}, como=LUIS)
    _, detalle = c.api("GET", f"/experiencias/{exp}", nota="ficha pública tras reordenar")
    _, catalogo = c.api("GET", "/experiencias?localidad=lican%20ray&por_pagina=50")
    item = next((x for x in catalogo.get("items", []) if x["id"] == exp), {})
    c.ver("Reordenar: HTTP 200 y la ficha pública muestra el nuevo orden", c1 == 200 and [f["id"] for f in detalle["fotos"]] == nuevo_orden)
    c.ver("La primera foto pasa a ser la principal en el catálogo", item.get("fotos") and item["fotos"][0]["id"] == nuevo_orden[0])
    borrar = nuevo_orden[1]
    url_borrada = next(f["url"] for f in detalle["fotos"] if f["id"] == borrar)
    c2, r2 = c.api("DELETE", f"/experiencias/{exp}/fotos/{borrar}", como=LUIS)
    d_borrada = descargar(f"/api{url_borrada}")[0]
    filas = c.bd("Galería en la BD", f"SELECT id, orden FROM fotos_experiencia WHERE experiencia_id = {exp} ORDER BY orden")
    c.ver("Eliminar: HTTP 200 y las restantes quedan con orden 0 y 1", c2 == 200 and sorted(f["orden"] for f in r2) == [0, 1])
    c.ver("El archivo eliminado ya no se sirve (404)", d_borrada == 404)
    c.ver("BD: 2 fotos en el orden esperado", filas == [[str(nuevo_orden[0]), "0"], [str(nuevo_orden[2]), "1"]])
    ESTADO["fotos_paseo"] = [nuevo_orden[0], nuevo_orden[2]]
    c.obs("; ".join(detalles) + f"; reordenar {nuevo_orden} → {c1}; principal en catálogo #{item.get('fotos', [{}])[0].get('id')}; "
          f"eliminar #{borrar} → {c2}, archivo → {d_borrada}; BD: {filas}.")


def pi_26(c: Caso):
    if "paseo" not in ESTADO:
        raise Bloqueado("PI-22 no publicó la experiencia")
    exp = ESTADO["paseo"]
    en_bd = lambda: int(uno(f"SELECT count(*) FROM fotos_experiencia WHERE experiencia_id = {exp}"))
    fotos_antes, archivos_antes = en_bd(), archivos_en_disco("experiencias")
    rechazos = [
        ("texto con extensión .jpg", "foto.jpg", b"esto no es una imagen", "image/jpeg", LUIS, 415, "La foto debe ser JPG, PNG o WebP"),
        ("PNG dañado (cabecera válida, contenido basura)", "danada.png", b"\x89PNG\r\n\x1a\n" + b"basura" * 200, "image/png", LUIS, 415, "No pudimos leer la imagen"),
        ("archivo de 10,5 MB (límite 10 MB)", "enorme.png", b"\x89PNG\r\n\x1a\n" + bytes(10_500_000), "image/png", LUIS, 413, "La foto no puede superar los 10 MB"),
        ("otra anfitriona (Rosa) sube una foto", "rosa.png", png(300, 200, (0, 0, 0)), "image/png", ROSA, 403, "Solo el dueño puede modificar esta experiencia"),
        ("una visitante (Valentina) sube una foto", "valentina.png", png(300, 200, (0, 0, 0)), "image/png", VALENTINA, 403, ""),
        ("sin sesión", "anonima.png", png(300, 200, (0, 0, 0)), "image/png", None, 401, ""),
    ]
    detalles = []
    for nombre, archivo, contenido, tipo, como, esperado, texto in rechazos:
        codigo, r = c.subir("POST", f"/experiencias/{exp}/fotos", "foto", archivo, contenido, tipo, como=como, nota=nombre)
        c.ver(f"{nombre}: HTTP {esperado}" + (f" con «{texto}»" if texto else ""), codigo == esperado and texto in mensaje(r))
        detalles.append(f"{nombre} → {codigo}")
    c.ver("Los rechazos no guardan filas ni archivos", en_bd() == fotos_antes and archivos_en_disco("experiencias") == archivos_antes)
    agregadas = []
    for i in range(8 - fotos_antes):
        codigo, r = c.subir("POST", f"/experiencias/{exp}/fotos", "foto", f"relleno{i}.png", png(640, 480, (20 * i, 120, 90)), "image/png",
                            como=LUIS, nota=f"completar la galería ({fotos_antes + i + 1}/8)")
        agregadas.append(codigo)
    c.ver(f"Completar la galería hasta 8: {len(agregadas)} subidas con HTTP 201", agregadas and all(x == 201 for x in agregadas))
    c9, r9 = c.subir("POST", f"/experiencias/{exp}/fotos", "foto", "novena.png", png(640, 480, (0, 0, 0)), "image/png", como=LUIS, nota="novena foto")
    ids = [int(x[0]) for x in psql(f"SELECT id FROM fotos_experiencia WHERE experiencia_id = {exp} ORDER BY orden")]
    c10, r10 = c.api("PUT", f"/experiencias/{exp}/fotos/orden", {"ids": ids[:-1]}, como=LUIS, nota="orden con una foto de menos")
    c11, r11 = c.api("DELETE", f"/experiencias/{exp}/fotos/999999", como=LUIS, nota="foto inexistente")
    c12, _ = c.api("DELETE", f"/experiencias/{exp}/fotos/{ids[0]}", como=ROSA, nota="otra anfitriona borra una foto")
    fotos_despues, archivos_despues = en_bd(), archivos_en_disco("experiencias")
    c.ver("Novena foto: HTTP 409 «La galería admite hasta 8 fotos…»", c9 == 409 and "La galería admite hasta 8 fotos" in mensaje(r9))
    c.ver("Reordenar con ids incompletos: HTTP 409 «La galería cambió mientras la editabas…»",
          c10 == 409 and "La galería cambió mientras la editabas" in mensaje(r10))
    c.ver("Borrar una foto inexistente: HTTP 404 «Foto no encontrada»", c11 == 404 and mensaje(r11) == "Foto no encontrada")
    c.ver("Otra anfitriona no puede borrar fotos: HTTP 403", c12 == 403)
    c.ver("BD: exactamente 8 fotos; en disco solo los archivos de las subidas aceptadas",
          fotos_despues == 8 and archivos_despues == archivos_antes + (8 - fotos_antes))
    c.obs("; ".join(detalles) + f"; completar {fotos_antes} → 8: {agregadas}; novena → {c9}; orden incompleto → {c10}; "
          f"foto inexistente → {c11}; Rosa borra → {c12}; fotos en BD {fotos_antes} → {fotos_despues}; "
          f"archivos en disco {archivos_antes} → {archivos_despues}.")


# --- Concurrencia: dos solicitudes simultáneas por los últimos cupos -----------------------------

# (cupos libres del día, [(quién, personas), ...]): todas las solicitudes de una ronda salen a la vez
RONDAS = [
    (2, [(VALENTINA, 2), (CAMILA, 2)]),
    (2, [(DIEGO, 2), (VALENTINA, 2)]),
    (2, [(CAMILA, 2), (DIEGO, 2)]),
    (2, [(TELEFONO_SEBASTIAN, 2), (VALENTINA, 2)]),
    (2, [(CAMILA, 2), (TELEFONO_SEBASTIAN, 2)]),
    (2, [(VALENTINA, 1), (CAMILA, 1), (DIEGO, 1), (TELEFONO_SEBASTIAN, 1)]),
    (3, [(VALENTINA, 2), (CAMILA, 2)]),
]


def simultaneas(c: Caso, exp: int, fecha: str, solicitudes: list[tuple[str, int]]) -> list[dict]:
    """Lanza las solicitudes en hilos que esperan en una barrera y salen juntas; mide cuándo empieza y termina cada una."""
    tokens = [c.token(quien) for quien, _ in solicitudes]  # el login va antes, para que no retrase a nadie
    barrera = threading.Barrier(len(solicitudes))
    resultados: list[dict] = [{} for _ in solicitudes]

    def enviar(i: int, quien: str, personas: int):
        correo = CORREO_SEBASTIAN if quien == TELEFONO_SEBASTIAN else quien
        cuerpo = {"experiencia_id": exp, "fecha": fecha, "personas": personas, "metodo_pago": "transferencia", "correo": correo}
        barrera.wait()
        inicio = time.perf_counter()
        codigo, r, _ = http("POST", f"{WEB}/api/reservas", cuerpo, tokens[i])
        resultados[i] = {"usuario": quien, "personas": personas, "codigo": codigo, "inicio": inicio, "fin": time.perf_counter(),
                         "reserva": r.get("id") if codigo == 201 else None, "mensaje": "" if codigo == 201 else mensaje(r)}

    hilos = [threading.Thread(target=enviar, args=(i, quien, personas)) for i, (quien, personas) in enumerate(solicitudes)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    return resultados


def pi_27(c: Caso):
    emp = ESTADO.get("emp_luis") or emprendimiento_de(LUIS, LICAN_RAY)
    codigo, r = c.api("POST", "/experiencias", {
        "emprendimiento_id": emp, "tipo": "senderismo", "titulo": CONCURRENCIA, "descripcion": "Experiencia creada por PI-27 para la prueba de concurrencia.",
        "precio_por_persona": 10000, "capacidad_maxima": 4, "localidad": "Lican Ray"}, como=LUIS, nota="preparación: experiencia propia del caso")
    if codigo != 201:
        raise Bloqueado(f"No se pudo crear la experiencia de la prueba (HTTP {codigo})")
    exp = r["id"]
    fechas = [dia(20 + i) for i in range(len(RONDAS))]
    codigo, _ = c.api("PUT", f"/experiencias/{exp}/disponibilidad",
                      {"dias": [{"fecha": f, "cupos": n} for f, (n, _) in zip(fechas, RONDAS)]}, como=LUIS,
                      nota="preparación: un día por ronda con sus últimos cupos libres")
    if codigo != 200:
        raise Bloqueado(f"No se pudo abrir la disponibilidad de la prueba (HTTP {codigo})")

    sin_sobreventa = mensajes_ok = sin_5xx = cupos_ok = bd_ok = en_paralelo = True
    resumen = []
    for n, (fecha, (iniciales, solicitudes)) in enumerate(zip(fechas, RONDAS), start=1):
        resultados = simultaneas(c, exp, fecha, solicitudes)
        personas = solicitudes[0][1]
        cabidas = min(iniciales // personas, len(solicitudes))
        sobrante = iniciales - cabidas * personas
        esperado_409 = ("Esta fecha ya no tiene cupos disponibles. Elige otra" if sobrante == 0
                        else f"Solo {'queda 1 cupo' if sobrante == 1 else f'quedan {sobrante} cupos'} para esta fecha")
        aceptadas = [x for x in resultados if x["codigo"] == 201]
        rechazadas = [x for x in resultados if x["codigo"] != 201]
        final_api = cupos(exp).get(fecha)
        cupos_bd, filas, reservadas = psql(
            f"SELECT d.cupos, count(r.id), coalesce(sum(r.personas), 0) FROM disponibilidad_experiencia d "
            f"LEFT JOIN reservas r ON r.experiencia_id = d.experiencia_id AND r.fecha = d.fecha AND r.estado IN ('pendiente', 'confirmada', 'pagada') "
            f"WHERE d.experiencia_id = {exp} AND d.fecha = '{fecha}' GROUP BY d.cupos")[0]
        solapadas = max(x["inicio"] for x in resultados) < min(x["fin"] for x in resultados)
        sin_sobreventa &= len(aceptadas) == cabidas and int(reservadas) <= iniciales
        mensajes_ok &= all(x["codigo"] == 409 and x["mensaje"] == esperado_409 for x in rechazadas)
        sin_5xx &= all(x["codigo"] < 500 for x in resultados)
        cupos_ok &= final_api == int(cupos_bd) == iniciales - len(aceptadas) * personas >= 0
        bd_ok &= int(filas) == len(aceptadas) and int(reservadas) == len(aceptadas) * personas
        en_paralelo &= solapadas
        t0 = min(x["inicio"] for x in resultados)
        c.pasos.append({
            "ronda": n, "fecha": fecha, "cupos_iniciales": iniciales, "solicitudes_simultaneas": [
                {**{k: v for k, v in x.items() if k not in ("inicio", "fin")},
                 "inicio_ms": round((x["inicio"] - t0) * 1000, 1), "fin_ms": round((x["fin"] - t0) * 1000, 1)} for x in resultados],
            "se_solaparon": solapadas, "cupos_finales_api": final_api, "cupos_finales_bd": int(cupos_bd),
            "reservas_activas_bd": int(filas), "personas_reservadas_bd": int(reservadas),
        })
        resumen.append(f"R{n}: {len(solicitudes)}×{personas} por {iniciales} cupos → {len(aceptadas)} aceptada(s), "
                       f"{len(rechazadas)}×{'/'.join(sorted({str(x['codigo']) for x in rechazadas})) or '—'}; cupos {iniciales} → {cupos_bd}")
    c.ver("En cada ronda se aceptan solo las solicitudes que caben en los cupos (sin sobreventa)", sin_sobreventa)
    c.ver("Las solicitudes que no alcanzan reciben 409 con el mensaje de cupos", mensajes_ok)
    c.ver("Ninguna respuesta 5xx (no hay choque de transacciones ni cupos negativos)", sin_5xx)
    c.ver("Cupos finales = iniciales − personas aceptadas, iguales en la API y en la BD, nunca negativos", cupos_ok)
    c.ver("BD: una fila por reserva aceptada y personas reservadas = personas aceptadas", bd_ok)
    c.ver("Las solicitudes de cada ronda se procesaron a la vez (sus tiempos se solapan)", en_paralelo)
    c.obs(f"Experiencia #{exp} (capacidad 4), {len(RONDAS)} rondas: " + "; ".join(resumen) + ".")


# --- Definición de los casos (la misma información alimenta la matriz) --------------------------

CASOS = [
    dict(id="PI-01", funcion=pi_01, flujo="A", hu="HU14, HU13, HU17", interfaces="INT-01, INT-02, INT-03", prioridad="Alta",
         escenario="Operación válida", objetivo="Una solicitud de reserva válida se guarda, descuenta cupos y avisa por correo.",
         precondiciones="Datos de datos_demo; Valentina Muñoz sin reservas en el sendero; el sendero tiene un día con 3 o más cupos.",
         datos=f"Valentina Muñoz ({VALENTINA}); «{SENDERO}»; primer día con ≥3 cupos; 2 personas; transferencia.",
         pasos="1. Iniciar sesión como Valentina. 2. Consultar cupos del día (GET /api/experiencias/{id}/disponibilidad). "
               "3. POST /api/reservas. 4. Volver a consultar cupos. 5. Consultar la fila en reservas. 6. Revisar Mailpit.",
         esperado="HTTP 201, estado «pendiente», total = precio × 2; cupos del día bajan en 2; una fila nueva en reservas; "
                  "correo «Recibimos tu solicitud…» a la visitante y «Nueva solicitud de reserva…» a la anfitriona.",
         evidencia="Respuesta HTTP, cupos antes/después, fila de la BD y asuntos de Mailpit."),
    dict(id="PI-02", funcion=pi_02, flujo="A", hu="HU16, HU15", interfaces="INT-01, INT-02", prioridad="Media",
         escenario="Consistencia", objetivo="La reserva creada aparece una sola vez para la visitante y la anfitriona la ve.",
         precondiciones="PI-01 ejecutado con PASS.", datos="Reserva creada en PI-01.",
         pasos="1. GET /api/reservas/mias como Valentina. 2. GET /api/experiencias/{id}/reservas como Rosa. 3. Contar filas en la BD.",
         esperado="La reserva aparece exactamente 1 vez en Mis reservas; la anfitriona la ve «pendiente» con el nombre «Valentina Muñoz»; 1 fila en la BD.",
         evidencia="Listados HTTP y conteo en la BD."),
    dict(id="PI-03", funcion=pi_03, flujo="A", hu="HU14, HU13", interfaces="INT-02", prioridad="Alta",
         escenario="Sin disponibilidad", objetivo="No se acepta una reserva en un día agotado.",
         precondiciones="La pesca con mosca tiene su primer día abierto agotado (0 cupos) por datos_demo.",
         datos=f"Valentina; «{PESCA}»; día con 0 cupos; 1 persona; efectivo.",
         pasos="1. Consultar la disponibilidad y ubicar el día con 0 cupos. 2. Contar reservas en la BD. 3. POST /api/reservas. 4. Volver a contar y consultar cupos.",
         esperado="HTTP 409 «Esta fecha ya no tiene cupos disponibles. Elige otra»; no se crea reserva; el día sigue con 0 cupos.",
         evidencia="Respuesta HTTP y conteos antes/después."),
    dict(id="PI-04", funcion=pi_04, flujo="A", hu="HU14", interfaces="INT-02", prioridad="Media",
         escenario="Valor límite", objetivo="Pedir un cupo más de los que quedan se rechaza sin sobreventa.",
         precondiciones="PI-01 ejecutado (el día quedó con cupos libres menores que la capacidad).",
         datos="Mismo día de PI-01; personas = cupos libres + 1.",
         pasos="1. Consultar cupos libres (N). 2. POST /api/reservas con N + 1 personas. 3. Contar reservas y consultar cupos.",
         esperado="HTTP 409 «Solo quedan N cupos para esta fecha»; no se crea reserva; los cupos no cambian.",
         evidencia="Respuesta HTTP y cupos antes/después."),
    dict(id="PI-05", funcion=pi_05, flujo="A", hu="HU14", interfaces="INT-01", prioridad="Alta",
         escenario="Datos inválidos", objetivo="El backend rechaza entradas inválidas con un mensaje comprensible y sin crear registros.",
         precondiciones="PI-01 ejecutado (se reutiliza su experiencia y fecha).",
         datos="Fecha 2020-01-01; sin método de pago; 0 personas; capacidad + 1; 2 noches; correo «no-es-un-correo»; experiencia 999999.",
         pasos="1. Contar reservas. 2. Enviar POST /api/reservas con cada variante. 3. Volver a contar.",
         esperado="422 con el mensaje de cada regla («Esa fecha ya pasó…», «Elige cómo vas a pagar», «admite hasta N personas», "
                  "«se reserva por un solo día», errores de campo) y 404 para la experiencia inexistente; ninguna reserva nueva.",
         evidencia="Código y mensaje de cada respuesta; conteo de la BD."),
    dict(id="PI-06", funcion=pi_06, flujo="A", hu="HU01, HU14, HU15", interfaces="INT-01", prioridad="Alta",
         escenario="Permisos", objetivo="Solo usuarios autorizados pueden reservar y confirmar.",
         precondiciones="PI-01 ejecutado (reserva pendiente de Rosa).",
         datos="Sin token; Rosa (dueña); Valentina (visitante); Juan Carlos (otro anfitrión).",
         pasos="1. POST /api/reservas sin token. 2. Rosa reserva su propio sendero. 3. Valentina y Juan Carlos intentan PATCH /confirmar. 4. Revisar la BD.",
         esperado="401 sin sesión; 403 «No puedes reservar tu propia experiencia»; 403 para la visitante; 404 para el anfitrión ajeno; la reserva sigue pendiente.",
         evidencia="Códigos HTTP y estado en la BD."),
    dict(id="PI-07", funcion=pi_07, flujo="B", hu="HU15, HU17", interfaces="INT-04, INT-03", prioridad="Alta",
         escenario="Operación válida + duplicado", objetivo="La anfitriona confirma la solicitud, se avisa por correo y no se puede confirmar dos veces.",
         precondiciones="Reserva de PI-01 en estado pendiente.", datos="Rosa Antinao; reserva de PI-01.",
         pasos="1. PATCH /api/reservas/{id}/confirmar como Rosa. 2. Revisar Mailpit. 3. Repetir el PATCH. 4. Consultar la BD.",
         esperado="200 «confirmada»; correo «¡Tu reserva está confirmada!…» a la visitante; la repetición da 409 «Esta reserva ya estaba confirmada».",
         evidencia="Respuestas HTTP, asunto en Mailpit y estado en la BD."),
    dict(id="PI-08", funcion=pi_08, flujo="B", hu="HU15, HU13, HU17", interfaces="INT-04, INT-03", prioridad="Alta",
         escenario="Liberación de cupos", objetivo="Rechazar una solicitud devuelve sus cupos y avisa al visitante.",
         precondiciones="Solicitud pendiente de Sebastián Torres (4 personas) en la cocina de fogón, creada por datos_demo.",
         datos=f"Rosa; reserva pendiente en «{COCINA}»; correo de aviso {CORREO_SEBASTIAN}.",
         pasos="1. Consultar cupos del día. 2. PATCH /rechazar como Rosa. 3. Consultar cupos. 4. Revisar Mailpit. 5. Repetir el PATCH.",
         esperado="200 «rechazada»; cupos del día + 4; correo «Tu solicitud para … no fue aceptada»; la repetición da 409 «Esta reserva fue rechazada».",
         evidencia="Cupos antes/después, respuestas HTTP y asunto en Mailpit."),
    dict(id="PI-09", funcion=pi_09, flujo="B", hu="HU18, HU17", interfaces="INT-05, INT-02, INT-03", prioridad="Alta",
         escenario="Operación válida", objetivo="Un pago en línea aprobado llega por webhook y deja la reserva pagada.",
         precondiciones="Reserva de PI-01 confirmada (PI-07); PROVEEDOR_PAGO=simulado.", datos="Valentina; reserva de PI-01.",
         pasos="1. POST /api/pagos. 2. POST /api/pagos/{id}/simular {aprobar: true}. 3. Consultar GET /api/pagos/{id} hasta que se resuelva. 4. Revisar la BD y Mailpit.",
         esperado="201 con URL /pagos/{id}/simulado; el webhook deja el pago «aprobado»; reserva «pagada» con método «en_linea»; correo «Pago recibido: …».",
         evidencia="Respuestas HTTP, filas de reservas y pagos, asunto en Mailpit."),
    dict(id="PI-10", funcion=pi_10, flujo="B", hu="HU18", interfaces="INT-05", prioridad="Media",
         escenario="Pago rechazado", objetivo="Un pago rechazado no cambia la reserva ni envía comprobante.",
         precondiciones="Reserva confirmada de Camila Rojas en la cabalgata (datos_demo).", datos=f"Camila ({CAMILA}); «{CABALGATA}».",
         pasos="1. POST /api/pagos. 2. POST /simular {aprobar: false}. 3. Consultar el pago. 4. Revisar la BD y Mailpit.",
         esperado="Pago «rechazado»; la reserva sigue «confirmada»; no llega correo «Pago recibido».",
         evidencia="Estado del pago, fila de la reserva y conteo de correos."),
    dict(id="PI-11", funcion=pi_11, flujo="B", hu="HU18", interfaces="INT-05", prioridad="Alta",
         escenario="Aviso falsificado", objetivo="El webhook rechaza avisos sin firma válida.",
         precondiciones="Reserva confirmada de Camila en la cabalgata; pago pendiente recién creado.",
         datos="Cuerpo {pago_id, estado: aprobado, monto} con X-Firma-Simulada inventada y sin cabecera.",
         pasos="1. POST /api/pagos como Camila. 2. POST /api/pagos/webhook con firma falsa. 3. Repetir sin firma. 4. Consultar pago y reserva.",
         esperado="401 «Firma inválida» en ambos; el pago sigue «pendiente» y la reserva «confirmada».",
         evidencia="Respuestas HTTP y filas de pagos/reservas."),
    dict(id="PI-12", funcion=pi_12, flujo="B", hu="HU18", interfaces="INT-05, INT-02", prioridad="Media",
         escenario="Pago no permitido", objetivo="No se puede pagar una reserva pendiente, gratuita o ajena.",
         precondiciones="datos_demo: palafito pendiente de Camila; huerta gratuita confirmada de Diego.",
         datos="Camila (palafito pendiente), Diego (huerta gratuita), Valentina (reserva de Camila).",
         pasos="1. POST /api/pagos para cada caso. 2. Contar pagos en la BD antes y después.",
         esperado="409 para la pendiente; 409 «Esta reserva es gratuita: no hay nada que pagar»; 404 para la ajena; ningún pago nuevo.",
         evidencia="Respuestas HTTP y conteo de pagos."),
    dict(id="PI-13", funcion=pi_13, flujo="B", hu="HU16, HU13", interfaces="INT-02, INT-04", prioridad="Media",
         escenario="Cancelación", objetivo="Cancelar una reserva devuelve los cupos y no admite más cambios.",
         precondiciones="Reserva de PI-01 activa (pagada tras PI-09).", datos="Valentina; reserva de PI-01.",
         pasos="1. Consultar cupos. 2. PATCH /cancelar como Valentina. 3. Consultar cupos. 4. Repetir. 5. Rosa intenta confirmarla.",
         esperado="200 «cancelada»; cupos + 2; repetir da 409 «Esta reserva ya estaba cancelada»; confirmar da 409.",
         evidencia="Respuestas HTTP y cupos antes/después."),
    dict(id="PI-14", funcion=pi_14, flujo="—", hu="HU01, HU03", interfaces="INT-06", prioridad="Media",
         escenario="Datos inválidos + duplicado", objetivo="El registro valida las entradas, evita duplicados y guarda la contraseña cifrada.",
         precondiciones="Ninguna cuenta prueba.s13.*@example.com (se borran al restablecer).",
         datos="Correo de Camila (duplicado); contraseñas «solamenteletras» y «abc1234»; sin nombre; sin correo ni teléfono; rol admin; cuenta nueva prueba.s13.<n>@example.com.",
         pasos="1. POST /api/auth/registro con cada variante. 2. Registro válido. 3. Login con el correo en mayúsculas y GET /api/auth/me. 4. Consultar la BD.",
         esperado="409 para el duplicado y 422 con su mensaje para el resto, sin crear la cuenta; el registro válido da 201 como visitante, "
                  "el login funciona y la contraseña queda como hash bcrypt.",
         evidencia="Respuestas HTTP y fila de usuarios."),
    dict(id="PI-15", funcion=pi_15, flujo="—", hu="HU10, HU11, HU21", interfaces="INT-01", prioridad="Baja",
         escenario="Regresión", objetivo="Tras los casos anteriores, la web, el proxy y el catálogo siguen funcionando.",
         precondiciones="App en marcha.", datos="Rutas /, /mis-reservas, /api/health, /api/docs; filtro localidad=Curarrehue.",
         pasos="1. GET / y /mis-reservas en nginx. 2. GET /api/health y /api/docs. 3. GET /api/experiencias?localidad=Curarrehue.",
         esperado="HTML de la SPA en ambas rutas; salud «ok» con la base conectada; Swagger 200; el filtro solo devuelve experiencias de Curarrehue.",
         evidencia="Códigos HTTP, tipo de contenido y listado filtrado."),
    dict(id="PI-19", funcion=pi_19, flujo="C", hu="HU04, HU06", interfaces="INT-01, INT-07", prioridad="Alta",
         escenario="Operación válida (perfil y página pública)",
         objetivo="El anfitrión completa el perfil de su emprendimiento y la página pública lo muestra tal como quedó guardado.",
         precondiciones="datos_demo: Luis Paillalef con «Cabañas Lican Ray» (sin descripción completa ni redes).",
         datos=f"Luis ({LUIS}); descripción, historia con salto de línea, Instagram como URL, Facebook con @, WhatsApp con espacios, sitio web sin https://.",
         pasos="1. GET /api/emprendimientos/mios como Luis. 2. PUT /api/emprendimientos/{id}. 3. GET /api/emprendimientos/{id} sin sesión. "
               "4. GET /emprendimientos/{id} en nginx (SPA). 5. Consultar la fila en la BD.",
         esperado="HTTP 200; teléfono y redes normalizados (usuario sin URL ni @, sitio con https://); la historia conserva el salto de línea; "
                  "la ficha pública sin sesión devuelve los datos nuevos; la ruta de la SPA responde 200; la fila y su fecha de actualización cambian.",
         evidencia="Respuestas HTTP, ficha pública y fila de emprendimientos."),
    dict(id="PI-20", funcion=pi_20, flujo="C", hu="HU05, HU06", interfaces="INT-07, INT-08", prioridad="Alta",
         escenario="Operación válida (identidad visual y portada)",
         objetivo="El anfitrión personaliza colores, relato y bloques, y administra la portada y la foto de perfil de su página.",
         precondiciones="PI-19 ejecutado; el emprendimiento tiene la portada generada por datos_demo.",
         datos="Colores #1F6F8B y #E0A458; relato; bloques gastronomía y normas activos, festividades inactivo con texto; "
               "portadas PNG 1800×600; foto de perfil PNG 400×400.",
         pasos="1. PUT /personalizacion. 2. PUT /portada. 3. Descargar la portada por /api/uploads. 4. PUT /foto. 5. Reemplazar la portada. "
               "6. DELETE /portada. 7. Ficha pública y BD.",
         esperado="HTTP 200 en cada paso; colores guardados en minúsculas; el bloque inactivo conserva su texto; la portada se sirve como image/png "
                  "idéntica a la enviada; al reemplazarla o quitarla, el archivo anterior da 404; la ficha pública refleja los cambios.",
         evidencia="Respuestas HTTP, descargas por nginx y fila de emprendimientos."),
    dict(id="PI-21", funcion=pi_21, flujo="C", hu="HU04, HU05", interfaces="INT-01, INT-07, INT-08", prioridad="Alta",
         escenario="Datos inválidos + permisos (emprendimiento)",
         objetivo="El perfil y la personalización rechazan datos inválidos, archivos no permitidos y a quien no es dueño, sin modificar nada.",
         precondiciones="PI-19 y PI-20 ejecutados.",
         datos="Color «rojo» y con CSS inyectado; bloque activo vacío; campo «fuente»; teléfono «123»; sitio «javascript:alert(1)»; Instagram con espacios; "
               "nombre en blanco; Rosa, Valentina y sin sesión; id 999999; portada de texto; foto de 5,5 MB.",
         pasos="1. Huella md5 de la fila y conteo de archivos. 2. Enviar cada variante. 3. Volver a calcular la huella y contar archivos.",
         esperado="422 con el mensaje de cada regla; 403 «Solo el dueño puede modificar este emprendimiento» para otro anfitrión y 403 para la visitante; "
                  "401 sin sesión; 404 para el inexistente; 415 y 413 para los archivos; la fila y la carpeta de fotos no cambian.",
         evidencia="Código y mensaje de cada respuesta; huella md5 y conteo de archivos antes/después."),
    dict(id="PI-22", funcion=pi_22, flujo="C", hu="HU07, HU13, HU10, HU12", interfaces="INT-01, INT-07", prioridad="Alta",
         escenario="Operación válida (publicar experiencia)",
         objetivo="El anfitrión publica una experiencia con su calendario y queda visible en el catálogo, en su panel y en la ficha pública.",
         precondiciones="PI-19 ejecutado; «Cabañas Lican Ray» no tiene experiencias.",
         datos=f"«{PASEO}»: acuática, $15.000, capacidad 6, Lican Ray, coordenadas; días hoy+3 (6 cupos), hoy+4 (6) y hoy+5 (4).",
         pasos="1. POST /api/experiencias. 2. PUT /disponibilidad. 3. GET /experiencias/mias. 4. GET /experiencias?localidad=lican ray. "
               "5. GET /experiencias/{id} y /disponibilidad sin sesión. 6. Consultar la BD.",
         esperado="201 activa y sin fotos; disponibilidad 200 con 3 días; aparece en Mis experiencias, en el catálogo (búsqueda en minúsculas) "
                  "y en la ficha pública con el emprendimiento y las coordenadas; una fila nueva con 3 días abiertos.",
         evidencia="Respuestas HTTP y filas de experiencias y disponibilidad."),
    dict(id="PI-23", funcion=pi_23, flujo="C", hu="HU07, HU13", interfaces="INT-01, INT-07", prioridad="Alta",
         escenario="Datos inválidos + permisos (publicación)",
         objetivo="La publicación y el calendario rechazan datos inválidos y a quien no es dueño, sin crear ni cambiar nada.",
         precondiciones="PI-22 ejecutado.",
         datos="Título en blanco, precio −1, capacidad 0, solo latitud, latitud 95, tipo «safari», emprendimiento de Rosa, Valentina, sin sesión; "
               "cupos 7 > 6, fecha 2020-01-01, fecha repetida, Rosa en el calendario.",
         pasos="1. Contar experiencias y leer el calendario. 2. POST /api/experiencias y PUT /disponibilidad con cada variante. 3. Volver a contar y leer.",
         esperado="422 con el mensaje de cada regla; 403 «Solo puedes publicar experiencias en tus emprendimientos»; 403 para la visitante; 401 sin sesión; "
                  "403 «Solo el dueño puede modificar esta experiencia» en el calendario ajeno; ninguna experiencia nueva y el calendario igual.",
         evidencia="Código y mensaje de cada respuesta; conteos antes/después."),
    dict(id="PI-24", funcion=pi_24, flujo="C", hu="HU09, HU10, HU14", interfaces="INT-01, INT-02, INT-07", prioridad="Alta",
         escenario="Editar, pausar y reanudar",
         objetivo="Editar una experiencia actualiza precio y cupos; pausarla la oculta y bloquea reservas; reanudarla la devuelve al catálogo.",
         precondiciones="PI-22 ejecutado (experiencia activa con 3 días abiertos).",
         datos="Precio 18.000, capacidad 6 → 4, descripción nueva; Valentina intenta reservar; Rosa intenta reanudar.",
         pasos="1. PUT sin «estado». 2. PUT completo. 3. Leer cupos. 4. PATCH /estado pausado. 5. Catálogo, ficha y calendario sin sesión; ficha como dueño. "
               "6. Reservar la pausada. 7. Rosa y Luis la reanudan. 8. Reservar 1 persona. 9. Consultar la BD.",
         esperado="422 sin estado; 200 al editar; los días con 6 cupos bajan a 4; pausada: fuera del catálogo, 404 en ficha y calendario públicos, "
                  "200 para el dueño, 404 «Esta experiencia no está disponible para reservar»; 403 para Rosa; reanudada vuelve al catálogo; "
                  "la reserva nueva cobra 18.000.",
         evidencia="Respuestas HTTP, cupos antes/después y fila de experiencias."),
    dict(id="PI-25", funcion=pi_25, flujo="C", hu="HU08, HU10", interfaces="INT-07, INT-08", prioridad="Alta",
         escenario="Operación válida (galería de fotos)",
         objetivo="Las fotos se suben, se comprimen a WebP, se sirven por nginx, se reordenan y se eliminan del disco.",
         precondiciones="PI-22 ejecutado (experiencia sin fotos).",
         datos="PNG 2400×1200, 800×600 y 1200×1600 generados por el script.",
         pasos="1. POST /fotos ×3. 2. Revisar formato y medidas en el disco del backend y descargar por /api/uploads. 3. PUT /fotos/orden invertido. "
               "4. Ficha pública y catálogo. 5. DELETE de la foto del medio. 6. Descargar la eliminada y consultar la BD.",
         esperado="201 con URL .webp y orden 0, 1, 2; guardadas como WebP con el lado mayor ≤ 1600 px (2400×1200 → 1600×800); servidas como image/webp; "
                  "el nuevo orden se ve en la ficha y la primera es la principal del catálogo; al eliminar quedan 2 con orden 0 y 1 y el archivo da 404.",
         evidencia="Respuestas HTTP, formato y medidas en disco, descargas por nginx y filas de fotos_experiencia."),
    dict(id="PI-26", funcion=pi_26, flujo="C", hu="HU08", interfaces="INT-07, INT-08", prioridad="Media",
         escenario="Valor límite + archivos inválidos (galería)",
         objetivo="La galería rechaza archivos que no son imágenes, demasiado grandes o de otros usuarios, y no admite más de 8 fotos.",
         precondiciones="PI-25 ejecutado (2 fotos en la galería).",
         datos="Texto con extensión .jpg; PNG dañado; archivo de 10,5 MB; Rosa, Valentina y sin sesión; PNG 640×480 hasta completar 8; novena foto; "
               "orden con un id de menos; foto 999999.",
         pasos="1. Contar fotos en la BD y archivos en disco. 2. Enviar cada archivo inválido. 3. Completar hasta 8 y subir la novena. "
               "4. Reordenar incompleto, borrar inexistente y borrar como Rosa. 5. Volver a contar.",
         esperado="415 «La foto debe ser JPG, PNG o WebP» y «No pudimos leer la imagen…»; 413 «no puede superar los 10 MB»; 403/403/401; "
                  "la novena da 409 «La galería admite hasta 8 fotos…»; 409 «La galería cambió…»; 404 «Foto no encontrada»; 403 para Rosa; "
                  "8 fotos en la BD y en disco solo los archivos aceptados.",
         evidencia="Código y mensaje de cada respuesta; conteos de la BD y del disco antes/después."),
    dict(id="PI-27", funcion=pi_27, flujo="A", hu="HU14, HU13", interfaces="INT-01, INT-02", prioridad="Alta",
         escenario="Concurrencia en los últimos cupos",
         objetivo="Dos (o más) solicitudes simultáneas por los últimos cupos de un día no generan sobreventa: solo se acepta la que cabe.",
         precondiciones="Luis crea una experiencia propia del caso (capacidad 4) y abre un día por ronda con sus últimos cupos libres.",
         datos="7 rondas: 5 × (2 visitantes piden 2 personas con 2 cupos libres); 4 visitantes piden 1 persona con 2 cupos; "
               "2 visitantes piden 2 personas con 3 cupos. Visitantes: Valentina, Camila, Diego y Sebastián.",
         pasos="1. Iniciar sesión con todos antes de la ronda. 2. Lanzar las solicitudes en hilos que esperan en una barrera y salen juntas. "
               "3. Medir inicio y fin de cada una. 4. Consultar cupos por la API y reservas y cupos en la BD.",
         esperado="En cada ronda se aceptan solo las solicitudes que caben (1, 1, 1, 1, 1, 2 y 1) con 201; las demás reciben 409 «Esta fecha ya no tiene "
                  "cupos disponibles. Elige otra» (o «Solo queda 1 cupo para esta fecha»); ningún 5xx; cupos finales = iniciales − aceptadas, "
                  "iguales en API y BD y nunca negativos; las solicitudes se solapan en el tiempo.",
         evidencia="Por ronda: código, mensaje y tiempos de cada solicitud; cupos por API y BD; reservas y personas en la BD."),
]


def entorno() -> dict:
    def cmd(*args):
        try:
            return subprocess.run(args, cwd=RAIZ, capture_output=True, text=True, encoding="utf-8").stdout.strip()
        except OSError:
            return ""
    return {
        "fecha": datetime.now().isoformat(timespec="seconds"),
        "rama": cmd("git", "rev-parse", "--abbrev-ref", "HEAD"),
        "commit": cmd("git", "rev-parse", "--short", "HEAD"),
        "commit_mensaje": cmd("git", "log", "-1", "--format=%s"),
        "docker": cmd("docker", "version", "--format", "{{.Server.Version}}"),
        "compose": cmd("docker", "compose", "version", "--short"),
        "web": WEB,
        "mailpit": MAILPIT,
        "contenedores": cmd("docker", "compose", "ps", "--format", "{{.Service}}: {{.Status}}").splitlines(),
    }


def restablecer():
    print("Restableciendo datos de prueba (datos_demo, Mailpit, cuentas prueba.s13)...")
    subprocess.run(["docker", "compose", "exec", "-T", "backend", "python", "-m", "scripts.datos_demo"],
                   cwd=RAIZ, check=True, capture_output=True)
    psql("DELETE FROM usuarios WHERE correo LIKE 'prueba.s13.%@example.com'")
    http("DELETE", f"{MAILPIT}/api/v1/messages")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sin-reset", action="store_true", help="no restablecer los datos antes de ejecutar")
    args = parser.parse_args()

    if not args.sin_reset:
        restablecer()
    salida = RAIZ / "pruebas" / "resultados" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    salida.mkdir(parents=True)
    info = entorno()
    resultados = []
    for meta in CASOS:
        caso = Caso({k: v for k, v in meta.items() if k != "funcion"})
        try:
            meta["funcion"](caso)
            r = caso.resultado()
        except Bloqueado as e:
            r = caso.resultado("BLOCKED", f"Bloqueado: {e}")
        except Exception as e:  # un error del script no es un defecto del producto: se informa aparte
            r = caso.resultado("BLOCKED", f"Error al ejecutar el caso: {type(e).__name__}: {e}")
        r["ejecutado"] = datetime.now().isoformat(timespec="seconds")
        resultados.append(r)
        (salida / f"{r['id']}.json").write_text(json.dumps(r, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"{r['id']}  {r['estado']:<8} {r['escenario']}" + (f"  ← {'; '.join(r['fallidas'])}" if r["fallidas"] else ""))

    totales = {e: sum(1 for r in resultados if r["estado"] == e) for e in ("PASS", "FAIL", "BLOCKED", "NOT RUN")}
    (salida / "resumen.json").write_text(json.dumps({"entorno": info, "totales": totales, "casos": resultados},
                                                    ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    lineas = [f"# Bitácora de ejecución — {info['fecha']}", "",
              f"Rama `{info['rama']}`, commit `{info['commit']}` ({info['commit_mensaje']}). Web {WEB}, Mailpit {MAILPIT}. "
              f"Docker {info['docker']}, Compose {info['compose']}.", "",
              f"Planificados {len(resultados)} · PASS {totales['PASS']} · FAIL {totales['FAIL']} · BLOCKED {totales['BLOCKED']} · NOT RUN {totales['NOT RUN']}", "",
              "| Caso | HU | Esperado | Obtenido | Estado | Evidencia |", "|---|---|---|---|---|---|"]
    for r in resultados:
        lineas.append(f"| {r['id']} | {r['hu']} | {r['esperado']} | {r['obtenido']} | **{r['estado']}** | `{r['id']}.json` |")
    (salida / "bitacora.md").write_text("\n".join(lineas) + "\n", encoding="utf-8")
    print(f"\nPASS {totales['PASS']} · FAIL {totales['FAIL']} · BLOCKED {totales['BLOCKED']} · NOT RUN {totales['NOT RUN']}")
    print(f"Evidencia en {salida.relative_to(RAIZ)}")
    return 1 if totales["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())

