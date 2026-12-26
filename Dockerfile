FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
COPY --chmod=0755 build/sjobs.pyz /usr/local/bin/sjobs
COPY tools/smoke.py /usr/local/tools/smoke.py
RUN mkdir /usr/local/build && ln -s /usr/local/bin/sjobs /usr/local/build/sjobs.pyz
WORKDIR /work
USER 65534:65534
ENV HOME=/tmp
ENTRYPOINT ["sjobs"]
CMD ["--help"]
