# Imagen derivada de Plane CE backend v1.5.3 con el parche de paginas de
# makeplane/plane PR #9757 (CRUD de paginas de proyecto en /api/v1/).
# Base fijada por digest: makeplane/plane-backend:v1.5.3
# El overlay (overlay/) es el resultado de aplicar pr-9757-pages.diff sobre el
# tag v1.5.3 (commit 940e27cb8a31c153d9a96cc17934235c0149c9c8), sin los tests.
# Regenerar el overlay: ./rebuild-overlay.sh <checkout de plane en v1.5.3>
FROM makeplane/plane-backend:v1.5.3@sha256:089694ff9a074367a621fcf535d5b855b8a15d03cdac77fd3ff0c50a44030f6a

# El build falla si los archivos originales de la base no son exactamente los de v1.5.3.
COPY base-v1.5.3.sha256 /tmp/plane-pages/base-v1.5.3.sha256
RUN cd /code/plane && sha256sum -c /tmp/plane-pages/base-v1.5.3.sha256

COPY overlay/ /code/plane/

# El build falla si el overlay copiado no es exactamente el parcheado, y compila el codigo.
COPY overlay.sha256 /tmp/plane-pages/overlay.sha256
RUN cd /code/plane && sha256sum -c /tmp/plane-pages/overlay.sha256 \
 && python -m py_compile \
      /code/plane/api/serializers/page.py \
      /code/plane/api/urls/page.py \
      /code/plane/api/views/page.py \
      /code/plane/api/urls/__init__.py \
 && rm -rf /tmp/plane-pages

LABEL org.opencontainers.image.title="homelab/plane-backend" \
      org.opencontainers.image.version="v1.5.3-pages" \
      org.opencontainers.image.base.name="makeplane/plane-backend:v1.5.3@sha256:089694ff9a074367a621fcf535d5b855b8a15d03cdac77fd3ff0c50a44030f6a" \
      work.kosmosys.plane.patch="makeplane/plane#9757 pages API"
