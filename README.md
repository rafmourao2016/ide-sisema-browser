# IDE-Sisema MG Browser

Plugin PyQGIS (compatível com **QGIS 3.22+** e **QGIS 4.x / Qt6**) para integração direta com os serviços públicos do **IDE-Sisema Minas Gerais** (SEMAD / IEF / IGAM / FEAM, `EPSG:4674`).

## Funcionalidades

- **Catálogo de Camadas (`Camadas`):** busca instantânea nas **1.523 camadas** (22 grupos e subgrupos temáticos) com cache local, carregamento **WMS**, **WFS** (filtrado pela área visível com **Map Tips** automáticos), streaming direto de rasters **GeoTIFF** via `/vsicurl/` e exportação multi-formato (**GPKG, DXF, XLSX, KML**).
- **Municípios & Entorno (`Municípios & Entorno`):** busca nos **853 municípios de MG** (com destaque de limite, Bacia Hidrográfica IGAM e URGA), identificação com 1 clique no mapa e **Análise de Entorno Ambiental** (`1 km`, `3 km`, `5 km`, `10 km`) com exportação CSV.
- **Triagem Ambiental DN 217 (`Triagem DN 217`):** cruzamento automático de **20 camadas estratégicas** (UCs Federais/Estaduais/Municipais, Zonas de Amortecimento 3 km e Plano de Manejo, Rios de Preservação Permanente, Reservas da Biosfera, Cavidades, Terras Indígenas e Quilombolas, Áreas Contaminadas, Barragens e PAEs, Mata Atlântica, Biomas, Outorgas, URA/URFBio e ZEE-MG) por **1 clique no mapa** ou **polígono ativo (CAR / área do empreendimento)**, com **Dossiê Técnico Ambiental em PDF (A4)**.
- **Filtros Rápidos (`Filtros`):** aplicação e presets de expressões SQL (`subsetString`).
- **Estilo & Prancha (`Estilo & Prancha`):** estilização categórica automática para WFS e exportação rápida de prancha A4 em **PDF** ou **PNG**.

## Licença

GPL-3.0-or-later — veja [LICENSE](LICENSE).
