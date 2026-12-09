# Example workspace: acme

A Django and DRF backend (`acme/api`) paired with a React and Vite frontend (`acme/web`). The server tests load these files, so they always parse.

The machine file is per person and never committed. For this example it would be `~/.config/gatekeeper/workspaces/acme.yml`:

```yaml
repos:
  acme/api: /Users/you/code/api
  acme/web: /Users/you/code/web
env_files:
  acme/api: /Users/you/.secrets/acme-api.env
dev_password_file: /Users/you/.secrets/acme-dev-password
postgres: services-container
```
