FROM node:22-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates openssh-client && rm -rf /var/lib/apt/lists/*

# SSH config: skip host key checking for the in-cluster git server
RUN mkdir -p /root/.ssh && \
    echo "Host git-server*\n  StrictHostKeyChecking no\n  UserKnownHostsFile /dev/null\n  IdentityFile /root/.ssh/id_ed25519" > /root/.ssh/config && \
    chmod 600 /root/.ssh/config

# Bake the repo into the image (use --build-arg GIT_TOKEN=... for private repos)
ARG REPO_URL=https://github.com/patientsknowbest/phr.git
ARG GIT_TOKEN=""
RUN if [ -n "$GIT_TOKEN" ]; then \
      git clone --depth 1 https://x-access-token:${GIT_TOKEN}@github.com/patientsknowbest/phr.git /workspace; \
    else \
      git clone --depth 1 ${REPO_URL} /workspace; \
    fi

WORKDIR /app

COPY package.json ./
RUN npm install --production

COPY agent.mjs ./

ENTRYPOINT ["node", "agent.mjs"]
