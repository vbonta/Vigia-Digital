# Panel de gestión

El panel de gestión (jefaturas, coordinación, calidad e informática) **ya no vive aquí**: lo sirve el servidor central, en `services/central/src/vigia_central/static/`, con módulos de JavaScript sin paso de compilación, igual que el panel de la estación de enfermería.

Por qué no React, por ahora:

- no hay dependencias de npm que auditar ni compilar en el servidor del hospital;
- el panel y la API se publican juntos, con la misma política de contenido;
- las dos interfaces del sistema comparten el mismo estilo de código y de pruebas.

Si la planilla de turnos necesita una interfaz más compleja (calendario con arrastrar y soltar, por ejemplo), se reevalúa entonces.

El panel de la **estación de enfermería** (alertas con sonido y luz, PIN) lo sirve el nodo maestro: ver `services/master/src/vigia_master/static/`.
