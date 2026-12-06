# Pruebas de integración y validaciones

Casos de prueba de los tres flujos de mayor riesgo:

- **Flujo A — solicitar una reserva** (HU14, HU13, HU17): SPA → nginx `/api` → FastAPI → PostgreSQL → Mailpit. Incluye la
  prueba de concurrencia PI-27: solicitudes simultáneas por los últimos cupos de un día no generan sobreventa.
- **Flujo B — gestionar y pagar la reserva** (HU15, HU16, HU18): FastAPI → PostgreSQL; pasarela simulada → webhook → PostgreSQL → Mailpit.
- **Flujo C — personalizar el emprendimiento y publicar la oferta** (HU04–HU09): perfil, identidad visual y página pública
  (PI-19 a PI-21), publicación, edición y pausa de experiencias (PI-22 a PI-24) y galería de fotos (PI-25, PI-26):
  FastAPI → PostgreSQL; FastAPI (Pillow) → volumen `uploads` → nginx `/api/uploads`.

El informe completo (versión, alcance, arquitectura, componentes, matriz de interfaces y de casos, incidencias, trazabilidad,
estrategia y conclusiones) está en [`Informe_Integracion_y_Pruebas.pdf`](Informe_Integracion_y_Pruebas.pdf).

## Ejecutar

Con la app levantada (`docker compose up -d --build`), desde la raíz del repositorio:

```bash
python pruebas/ejecutar_pruebas.py              # restablece los datos de prueba y ejecuta PI-01 a PI-15 y PI-19 a PI-27
python pruebas/ejecutar_pruebas.py --sin-reset  # sobre el estado actual
```

Antes de ejecutar, el script deja un estado inicial conocido: corre `scripts.datos_demo`, vacía Mailpit y borra las
cuentas `prueba.s13.*@example.com` que crea PI-14 (`datos_demo` también borra las experiencias y fotos que crean PI-19 a PI-27).
Solo usa la biblioteca estándar de Python y `docker compose exec` (las imágenes de prueba las genera el script; el formato
y las medidas de las fotos guardadas se leen con Pillow dentro del contenedor backend). Lee `WEB_PORT` y `MAIL_UI_PORT`
del `.env` (o las variables `WEB_URL` y `MAILPIT_URL`) y se conecta por `127.0.0.1`: en Windows, `localhost` prueba
primero IPv6 y suma ~2 s a cada petición, lo que falsearía los tiempos de PI-27.

Un caso es **PASS** solo si la respuesta HTTP **y** el efecto en el componente conectado (fila en la base, cupos,
correo en Mailpit, archivo en el volumen de fotos) son los esperados. La evidencia queda en `pruebas/resultados/<fecha-hora>/`:

| Archivo | Contenido |
| --- | --- |
| `bitacora.md` | Esperado, obtenido y estado de cada caso |
| `resumen.json` | Entorno (rama, commit, versiones, contenedores) y resultados |
| `PI-XX.json` | Peticiones y respuestas, consultas a la base y verificaciones del caso |

## Casos que no ejecuta el script

| Caso | Por qué | Cómo |
| --- | --- | --- |
| PI-16 (BUG-01) | Requiere cambiar `.env` y reiniciar el backend | `API_PORT=8100` y `BACKEND_URL=http://localhost:8100`, `docker compose up -d backend`, pagar una reserva confirmada con la pasarela simulada. Evidencia en `resultados/PI-16/` |
| PI-17, PI-18 | Prueban la interfaz: se ejecutan a mano en el navegador con capturas | Ver los casos representativos del informe |
