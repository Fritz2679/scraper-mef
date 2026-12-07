# Monitor de inversión pública

Recolecta, guarda y sirve la ejecución del gasto y de la inversión pública del MEF (Perú) por departamento, nivel de gobierno,
función y municipalidad, y arma los informes en Excel que se entregan a los suscriptores.

Solo usa datos públicos del Estado: Consulta Amigable y datos abiertos del MEF, más el IPC de Lima (INEI, o la API pública
de estadísticas del BCRP como respaldo).

```
monitor-fiscal/
├── app/                      API (FastAPI) y lógica
│   ├── main.py                   endpoints: descargas, cargas, cuadros, contraste, variaciones, proyectos, IPC, scrapers
│   ├── informe.py                el informe semanal en Excel (línea de comandos)
│   ├── db.py, carga.py           base de datos (Postgres o SQLite) y lectura de lo que producen los scrapers
│   ├── catalogo.py               las 9 bases y los departamentos
│   └── fiscal/                   cuadros (ejecucion), contraste con el MEF (controles), IPC (ipc), lanzador de GitHub (mef)
├── FISCAL/                   scrapers: notebooks de Colab, su versión para GitHub Actions y el contexto del proyecto
│   └── CONTEXTO_PROYECTO.md      cómo funciona Consulta Amigable y qué decisiones se tomaron (léelo antes de tocar un scraper)
├── tests/                    70 pruebas (pytest; SQLite, o Postgres con PRUEBA_DATABASE_URL)
├── .github/workflows/        tareas programadas y manuales (fiscal_*.yml, neon_*.yml)
├── Dockerfile, render.yaml   despliegue del API
└── .env.example              variables de entorno
```

## Puesta en marcha local

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest                                   # 70 pruebas
cp .env.example .env                     # y edítalo; en local sirve DATABASE_URL=sqlite:///local.db
uvicorn app.main:app --reload            # http://localhost:8000/docs
```

## Variables de entorno

| Variable | Para qué |
|---|---|
| `DATABASE_URL` | Postgres (por ejemplo Neon) o `sqlite:///archivo.db` para probar |
| `APP_USUARIO`, `APP_CLAVE` | Acceso con usuario y contraseña; sin `APP_CLAVE`, el API queda abierto (solo uso local) |
| `GITHUB_REPO`, `GITHUB_ACCIONES_TOKEN` | Para lanzar y vigilar los scrapers desde el API (`dueño/repositorio` y un token fine-grained con Actions lectura y escritura) |

En GitHub, el secreto `DATABASE_URL` (Settings → Secrets and variables → Actions) lo usan todos los flujos.

## El informe semanal

```bash
python -m app.informe --departamento 16                      # inversión de Loreto, último mes con datos
python -m app.informe --departamento 22 --sector gasto --salida informes
```

Departamentos: 16 Loreto, 22 San Martín, 25 Ucayali (el resto, en `app/catalogo.py`). El Excel lleva el cuadro por nivel de
gobierno y función, el avance del PIM, las principales variaciones y la variación real con el IPC de Lima.

## Cómo se actualizan los datos

| Flujo (`.github/workflows/`) | Cuándo | Qué hace |
|---|---|---|
| `fiscal_datos_abiertos.yml` | días 3 y 4 de cada mes | **Proceso principal.** Gasto, ingresos y proyectos desde los datos abiertos del MEF |
| `fiscal_datos_abiertos_vigilancia.yml` | lunes | Carga si el MEF publicó tarde un archivo mensual |
| `fiscal_scraper.yml` | día 2 | Último mes cerrado desde Consulta Amigable (+ `fiscal_respaldo.yml` si falla) |
| `fiscal_ingresos.yml` | día 2 | Ingresos de gobiernos regionales y locales |
| `fiscal_procesamiento.yml`, `fiscal_proyectos.yml` | al terminar el scraper | Excel procesados y proyectos detrás de las variaciones |
| `fiscal_prueba_mef.yml`, `neon_*.yml` | a mano | Prueba de conexión y mantenimiento de la base |

**Antes de activarlos** crea el secreto `DATABASE_URL`: sin él los flujos programados fallan. El MEF usa un antibots
(Incapsula) y con 6 consultas simultáneas devolvió páginas cruzadas: deja `FISCAL_WORKERS` en 3.

## Qué se quitó respecto del repositorio de origen

Este repositorio es el módulo fiscal desacoplado de un proyecto mayor: se dejaron fuera los demás sectores (pesca, empleo,
hidrología, hidrocarburos, exportaciones, manufactura), la página web con su marca institucional, los enlaces de invitación,
el almacén de Drive y las hojas ESTAD. No quedan logos, nombres de instituciones ni carpetas de Drive de otras personas.

## Pendiente antes de vender

- [ ] Elegir **nombre**, **licencia** (no hay archivo `LICENSE`: sin él, el código es de uso privado) y **dominio**.
- [ ] Probar un ciclo real: `fiscal_datos_abiertos.yml` con `cargar` activado, contra una base nueva.
- [ ] Revisar la muestra de datos de un departamento contra la web de Consulta Amigable.
- [ ] Interfaz web propia para los clientes (hoy el API tiene `/docs` y descargas, sin página de usuario).
- [ ] SEACE (licitaciones): no está en este repositorio; es la segunda fase del producto.
- [ ] `FISCAL/automatizacion/consulta_amigable/gasto_funcion.py` y `fiscal_gasto_funcion.yml` publican un CSV en una rama
  `estudios-datos`: renómbrala o quita el flujo si no lo usas.
