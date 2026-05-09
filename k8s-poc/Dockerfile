FROM node:22-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates openssh-client && rm -rf /var/lib/apt/lists/*

# SSH config: skip host key checking for the in-cluster git server
RUN mkdir -p /root/.ssh && \
    printf "Host *\n  StrictHostKeyChecking no\n  UserKnownHostsFile /dev/null\n  IdentityFile /root/.ssh/id_ed25519\n" > /root/.ssh/config && \
    chmod 600 /root/.ssh/config

# Bake the repo into the image
COPY workspace /workspace

WORKDIR /app

COPY package.json ./
RUN npm install --production

COPY agent.mjs ./

ENTRYPOINT ["node", "agent.mjs"]
