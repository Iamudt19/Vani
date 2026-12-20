FROM ubuntu:24.04
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends asterisk python3 \
    && rm -rf /var/lib/apt/lists/*
RUN test -n "$(find /usr/lib -name app_audiosocket.so -print -quit)" \
    && test -n "$(find /usr/lib -name func_shell.so -print -quit)"
COPY transfer.py /usr/share/asterisk/agi-bin/transfer.py
RUN chmod 755 /usr/share/asterisk/agi-bin/transfer.py \
    && mkdir -p /handoffs && chown asterisk:asterisk /handoffs
CMD ["sh", "-c", "chown asterisk:asterisk /handoffs && exec asterisk -f -U asterisk -G asterisk"]
