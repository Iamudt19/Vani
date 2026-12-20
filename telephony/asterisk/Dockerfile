FROM ubuntu:24.04
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends asterisk \
    && rm -rf /var/lib/apt/lists/*
RUN test -n "$(find /usr/lib -name app_audiosocket.so -print -quit)" \
    && test -n "$(find /usr/lib -name func_shell.so -print -quit)"
CMD ["asterisk", "-f", "-U", "asterisk", "-G", "asterisk"]
