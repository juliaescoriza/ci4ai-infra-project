FROM nginx:1.30.8-alpine@sha256:8eb04fe3b385090e9aa02961f77398ad09b6bf33ab07f6669a5bb7acce22c0d3
ARG RELEASE
LABEL org.opencontainers.image.title="North Quay Museum catalogue" \
      org.opencontainers.image.version="${RELEASE}"
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY style.css chart.png /srv/catalogue/
COPY objects/ /srv/catalogue/objects/
COPY releases/${RELEASE}.html /srv/catalogue/index.html
RUN sed -i "s/@RELEASE@/${RELEASE}/g" /etc/nginx/conf.d/default.conf
EXPOSE 8080
