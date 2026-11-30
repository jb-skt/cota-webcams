# Ritmo de las webcams de Baqueira Beret

Medición de una semana (del 30 de noviembre al 7 de diciembre de 2026) de
cada cuánto se renuevan las imágenes de las webcams que publica
[Baqueira Beret](https://www.baqueira.es/es/webcams): cuándo se sube cada foto
fija, a qué hora se tomó y cada cuánto hace Roundshot sus panorámicas de 360°.

Sólo se leen las cabeceras públicas de las imágenes y, al cambiar, el EXIF de
los primeros 64 KB. Las imágenes no se guardan.

- `ritmo.py`: mide (`sondea`) y resume (`analiza`).
- `.github/workflows/mide.yml`: lo corre en GitHub Actions, en trabajos de unas
  6 horas encadenados.
- `datos/`: lo medido (`eventos.csv`, `latidos.csv`) y el resumen (`resumen.json`).
