# notify-relay — renders message envelopes (docs/message-format.md) and the
# to Telegram HTML and posts them to the Bot API.
#
# Direct call to the Telegram Bot API (api.telegram.org/bot<TOKEN>/sendMessage).
# No docker socket, no inter-container exec, no extra binaries.
# Just Node + HTTP, and the error tracker's SDK (report.js). The bot token comes
# from $TELEGRAM_BOT_TOKEN in the env.

FROM node:26-trixie-slim

WORKDIR /app
COPY package.json package-lock.json /app/
RUN npm ci --omit=dev --ignore-scripts && npm cache clean --force
COPY server.js app.js render.js report.js /app/

ENV NOTIFY_RELAY_PORT=8090

EXPOSE 8090

USER node
CMD ["node", "server.js"]
