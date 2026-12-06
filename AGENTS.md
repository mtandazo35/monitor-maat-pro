# AGENTS.md — protocolo para constructores (Codex / Antigravity)

Este repo es **monitor-maat-pro**: panel multi-tenant de VPN (FastAPI + Jinja + Vue 3 por CDN
en los templates) sobre SQLite. En producción. Claude orquesta, revisa y commitea; vos (el
constructor) solo escribís el código de la tarea asignada.

## Escritura de archivos
- Escribí SOLO con tu herramienta de parches/edición de archivos. **Nunca** con comandos de shell
  (`echo`, `cat >`, `Set-Content`): rompen tildes (→ `?`), meten BOM y CRLF.
- Codificación **UTF-8 sin BOM** y finales de línea **LF**. El repo tiene `.gitattributes eol=lf`.
- No reformatees archivos enteros; tocá solo lo necesario para la tarea.

## Estilo
- Python 3.11, una sentencia por línea, nombres en inglés para símbolos, **texto visible al
  usuario en español**. Imitá el archivo vecino (nombres, comillas, docstrings con el *porqué*).
- Antes de llamar algo: leé su firma real en el archivo (no la inventes) y verificá que el nombre
  no exista ya (incluidos tests). No agregues dependencias nuevas.

## Base de datos (SQLite)
- El schema vive en `web/app/db.py`. Las migraciones son **aditivas e idempotentes**: se comprueba
  `PRAGMA table_info(tabla)` y solo se hace `ALTER TABLE ... ADD COLUMN` si falta (ver líneas ~169-176).
- `list_vpn_users` y `list_networks` hacen `SELECT *`: una columna nueva aparece sola en el dict y
  en el JSON de la API. No hace falta tocar el SELECT.
- Nunca borres ni renombres columnas ni datos. Nada de datos reales (IPs: RFC 5737 `192.0.2.x`).

## Límites
- Modificá SOLO los archivos que la tarea lista en "Solo puedes modificar". Nada fuera de eso.
- Prohibido: `git` (commits/push los hace Claude), instalar paquetes, Docker, SSH, tocar servidores,
  la lógica VPN/OpenVPN/WireGuard/CCD/rutas, Kuma, el firewall.
- Tu sandbox **no** tiene Docker ni red. `python`/`pytest` corren si las deps ya están instaladas;
  lo que no puedas correr, marcalo `NO CORRIDA` y lo prueba Claude.

## Pruebas
- Corré en la MISMA vuelta todas las pruebas que pida la tarea. Las unitarias de DB usan una base
  temporal (`tmp_path`), nunca la real.

## Informe (EMPIEZA con esta línea, sin nada antes)
```
ESTADO: COMPLETED | INCOMPLETE | FAILED | BLOCKED | QUOTA_EXCEEDED | TIMEOUT
ARCHIVOS: <creados / modificados / borrados>
PRUEBAS: <cada prueba pedida> → PASÓ | FALLÓ | NO CORRIDA (con el comando)
PENDIENTE: <lo que no hiciste y por qué, o «nada»>
SUPUESTOS: <lo que diste por hecho sin estar en el encargo, o «ninguno»>
```
No escribas «VERIFIED»: eso lo decide Claude tras revisar el diff y correr las pruebas.
