# Monitor de inversión pública · plan de producto (30 días)

Estado: borrador. Los campos entre [corchetes] los completa el dueño del proyecto.

## 1. Qué se vende

**Un informe semanal (Excel + correo/WhatsApp) sobre la ejecución de la inversión pública en regiones y municipios de la Amazonía.**

Lo que el sistema ya produce (ver `FISCAL/CONTEXTO_PROYECTO.md`):

| Entregable | Fuente | Detalle |
|---|---|---|
| Presupuesto (PIM) y devengado mensual de inversión (genérica 6-26) | MEF · Consulta Amigable + datos abiertos | Por función, nivel de gobierno (Nacional, Regional, Local) y departamento |
| Avance de ejecución y variaciones | Cálculo propio | Mes contra mes y año contra año, en soles corrientes y reales (IPC) |
| Ingresos de gobiernos regionales y locales | MEF | |
| Proyectos detrás de las variaciones | MEF | Los de mayor cambio de ejecución |
| Contraste contra la página oficial | Control propio | Cuadre con tolerancia de 5 soles |

**Diferenciador:** los datos se contrastan automáticamente contra el MEF y se actualizan solos cuando el MEF publica.

**No prometer todavía:** alertas de licitaciones (SEACE no está en el repo; es la fase 2), cobertura de todo el país (hoy: Loreto, San Martín y Ucayali; el scraper admite 25 departamentos pero hay que verificar el tiempo de corrida).

## 2. A quién

1. **Proveedores y constructoras del Estado** que quieren saber qué entidad tiene presupuesto sin ejecutar.
2. **Consultoras y estudios** que preparan diagnósticos o planes regionales.
3. **Periodistas y ONG** de control ciudadano.
4. **Gestores de municipios y gobiernos regionales** que se comparan con sus pares.

## 3. Oferta y precios (a validar)

| Plan | Contenido | Precio |
|---|---|---|
| Piloto | 4 semanas del informe de 1 departamento, a cambio de feedback y testimonio | Gratis o 10 USD |
| Mensual | Informe semanal de 1 departamento | 25 USD/mes |
| Regional | 3 departamentos + ranking de municipios | 60 USD/mes |
| A medida | Reporte puntual de una entidad o una función | 50 a 150 USD |

Meta de validación: **3 pilotos** en 3 semanas y **al menos 1 pago** antes de invertir en publicidad.

## 4. Presupuesto (350 USD)

| Concepto | USD |
|---|---|
| Dominio | 15 |
| Servidor (Render o VPS) y base (Neon, capa gratuita para empezar) | 10 |
| Envío de correos (capa gratuita) | 0 |
| Publicidad de prueba (LinkedIn o Meta, solo después del primer piloto) | 80 |
| Reserva | 245 |

No gastar en cursos, mentores ni herramientas de pago hasta tener un cliente.

## 5. Calendario

**Semana 1 · Preparar**
- [ ] Repositorio nuevo y limpio con solo el módulo fiscal (sin logo, banner ni texto BCRP).
- [ ] Generar la muestra: un Excel de un departamento con el último mes cerrado.
- [ ] Elegir nombre y dominio. Publicar `PRODUCTO/landing/index.html` y poner el correo y WhatsApp reales.

**Semana 2 · Conseguir interesados**
- [ ] Lista de 50 contactos (LinkedIn, cámaras de comercio, colegios de ingenieros, grupos de proveedores del Estado).
- [ ] Mensaje corto (sección 6) con enlace a la muestra. Meta: 5 respuestas.

**Semana 3 · Pilotos**
- [ ] 3 pilotos: informe semanal por correo.
- [ ] Preguntar a cada uno: ¿qué decisión tomaste con esto? ¿pagarías? ¿cuánto?

**Semana 4 · Decidir**
- [ ] Si hay pago o intención clara: automatizar el envío semanal y abrir el plan mensual.
- [ ] Si no: cambiar de nicho (hidrología o exportaciones) con el mismo método. No gastar más.

## 6. Mensaje de contacto (borrador)

> Hola [nombre], soy [tu nombre]. Armé un informe semanal que muestra qué entidades de [departamento] tienen presupuesto de inversión sin ejecutar y en qué funciones, con datos del MEF contrastados. Te dejo una muestra: [enlace]. ¿Te sirve para [su caso: identificar entidades que van a contratar / preparar diagnósticos]? Busco 3 personas para probarlo gratis 4 semanas.

## 7. Orden técnico del repositorio nuevo

Pasos para desacoplar el módulo fiscal (a hacer en un repositorio separado):

1. Copiar `PAGINA/app/fiscal/`, `db.py`, `carga.py`, `catalogo.py` y `FISCAL/automatizacion/` y sus pruebas.
2. Quitar de `static/` los recursos con marca BCRP (`logo_bcrp.*`, `bcrp.js`, `bcrp_excel.py`) y las referencias en `main.py`.
3. Cambiar `REPO` (`mef.py`) y `render.yaml` al repositorio y la base nuevos.
4. Añadir un script que genere el informe semanal y lo envíe (correo o Telegram).
5. Mantener las pruebas (pytest) y los workflows de control de calidad.

## 8. Reglas

- Solo datos públicos del Estado. No vender datos personales (Ley 29733).
- Respetar términos de uso y `robots.txt`; pocas conexiones y pausas (el MEF usa Incapsula).
- No usar nombres ni logos de instituciones. No sugerir respaldo oficial.
- Exportaciones (Infotrade/SUNAT): revisar términos antes de revender.
- Documentar que el proyecto es propio, por si hubiera dudas sobre la propiedad: fecha de inicio, historial de commits y que se hizo fuera de la jornada. Si el proyecto se presentó a la institución, considerar avisar por escrito que el producto comercial es aparte.
