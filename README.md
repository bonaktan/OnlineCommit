# OnlineCommit

**Use of AI Declaration**: This software is fulyl vibecoded to solve a very specific problem with the developemnt of [bonaktan/DND](https://github.com/bonaktan/DND)

OnlineCommit gives collaborators a browser workspace for submitting game assets to `bonaktan/DND`. Each account writes to its own `assets/<username>` branch. The backend checks the previewed revision and the pull request's file scope before sending the batch to GitHub. The maintainer reviews the resulting pull request into `main`.

## Run locally

Use Python 3.11 or newer and Node.js 22 or newer. Run these commands from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
npm ci --prefix frontend
npm run build --prefix frontend
python -m backend.server account alex
```

The account command prompts for a password and stores a salted hash in `.onlinecommit-accounts.json`. Run the command again to change a password, or add `--remove` to revoke an account. Usernames use lowercase letters, numbers, and hyphens. The username determines the branch, such as `assets/alex`.

Provide `ONLINECOMMIT_GITHUB_TOKEN` in the server environment. A repository-scoped fine-grained token needs **Contents** and **Pull requests** read/write permission. [GitHub credential permissions](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens)

Start the Python service.

```sh
python -m backend.server
```

Open [the local workspace](http://127.0.0.1:8000). The Python service serves the built React app and the API from the same origin.

For Vite hot reload, start the backend with `ONLINECOMMIT_ORIGIN=http://127.0.0.1:8000,http://localhost:5173`, run `npm run dev --prefix frontend`, and open [the Vite workspace](http://localhost:5173). The Vite proxy targets port 8000.

## Deploy on Home-Server

Run this Compose project on the same Docker host as Home-Server. Its nginx reaches `onlinecommit-frontend:80` over `home-server_shared_infra_net`. The frontend serves the built Vite app and forwards `/api/` to Python on the project network. Neither container publishes a host port.

Copy `.env.example` to `.env` and set `ONLINECOMMIT_GITHUB_TOKEN`. Set `ONLINECOMMIT_ORIGIN` to the public HTTPS origin if you use a different hostname. Set `ONLINECOMMIT_PROXY_NETWORK` if you use a different Home-Server Compose project name.

```sh
docker compose up -d --build
docker compose exec backend python -m backend.server account alex
```

The named `accounts` volume keeps collaborator accounts across container updates. Back it up as part of the deployment.

Copy [the nginx vhost](deploy/home-server-nginx.conf) to Home-Server's `infra/nginx/conf.d/external/onlinecommit.conf`. Update the hostname and certificate paths if needed. Configure your DNS or Cloudflare Tunnel hostname to reach Home-Server's nginx. From the Docker host, check and reload nginx.

```sh
docker exec infra-nginx nginx -t
docker exec infra-nginx nginx -s reload
```

The vhost and frontend proxy both allow 55 MiB request bodies for base64-encoded batches.

## Submit a batch

1. Sign in and stage up to 32 files. Each file can be up to 20 MiB, with 40 MiB per batch.
2. Enter each destination relative to `assets/`. For Tiled assets, stage maps, tilesets, and images at the paths their references resolve to.
3. Choose **Preview batch** and click a staged file to inspect it. For replacements, switch between **Side by side** and **Changes**. Pink marks changed areas. Animated sprites can be played or stepped frame by frame, with frame durations shown.
4. Choose **Submit for review**. Follow the pull request link or stage another batch. An existing open PR for the collaborator branch receives the new commit.

The review header shows the exact baseline ref and commit. A new branch starts from `main`. With an open PR, the baseline is the collaborator's head. Tiled dependencies in the staged view use staged files first and the pinned repository revision otherwise. To inspect the effect of a changed dependency on an unchanged map, include the map in the preview batch. The original editable files go into Git, and unchanged files are skipped.

If GitHub fails after updating the branch, use **Submit for review** again on the same preview. It can finish creating the pull request without repeating the commit. If the branch or `main` moved after preview, generate a fresh preview when prompted. If a closed or squash-merged PR leaves its branch ahead of `main`, the maintainer must reconcile or remove that branch before a fresh batch can start.

The renderer supports raster images, Aseprite sprites and animations, and Tiled orthogonal maps and finite isometric maps with tilesets. It flags unsupported render features and missing references in the preview. Tiled tile animations and Aseprite dependencies in Tiled use a still frame.

## Server configuration

| Variable | Purpose |
| --- | --- |
| `ONLINECOMMIT_GITHUB_TOKEN` | Required repository credential. Keep it in the server environment. |
| `ONLINECOMMIT_REPOSITORY` | Target owner/repository. Defaults to `bonaktan/DND`. |
| `ONLINECOMMIT_ACCOUNTS` | Path to the account store. Defaults to `.onlinecommit-accounts.json`. |
| `ONLINECOMMIT_SECRET` | Optional high-entropy secret for signing previews. Keeping it stable lets an existing preview signature survive a server restart. |
| `ONLINECOMMIT_BIND` | Listening address. Defaults to `127.0.0.1`. |
| `ONLINECOMMIT_PORT` | Listening port. Defaults to `8000`. |
| `ONLINECOMMIT_ORIGIN` | Allowed browser origins. Comma-separated. Defaults to `http://127.0.0.1:<port>`. |

For collaborator access, put the service behind an HTTPS reverse proxy and configure the public HTTPS origin. Preserve the browser's Origin header and allow at least 55 MiB per request. Keep the account store private. Sessions are in memory, so collaborators sign in again after a restart.

## Checks

```sh
python -m unittest -v backend.test_repository
python -m unittest discover -s tests -v
npm run build --prefix frontend
```

The repository tests use a fake GitHub. They cover branch scope, stale previews, existing pull requests, and retry after branch update.
