"""Commands that store, read, list, and remove credentials in the secret store."""

from __future__ import annotations

import typer
from rich.console import Console

from hachi.core.config import read_env
from hachi.core.security import CredentialVault

console = Console()


keys_app = typer.Typer(help="Manage named API keys and credentials in the secure vault.")

KNOWN_CREDENTIAL_KEYS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "Anthropic LLM provider",
    "OPENAI_API_KEY": "OpenAI-compatible provider",
    "GOOGLE_CLIENT_ID": "Google OAuth client ID (legacy)",
    "GOOGLE_CLIENT_SECRET": "Google OAuth client secret (legacy)",
    "HACHI_OAUTH_GOOGLE_CLIENT_ID": "Google connector client ID",
    "HACHI_OAUTH_GOOGLE_CLIENT_SECRET": "Google connector client secret",
    "HACHI_OAUTH_SLACK_CLIENT_ID": "Slack connector client ID",
    "HACHI_OAUTH_SLACK_CLIENT_SECRET": "Slack connector client secret",
    "HACHI_OAUTH_DISCORD_CLIENT_ID": "Discord connector client ID",
    "HACHI_OAUTH_DISCORD_CLIENT_SECRET": "Discord connector client secret",
    "HACHI_OAUTH_NOTION_CLIENT_ID": "Notion connector client ID",
    "HACHI_OAUTH_NOTION_CLIENT_SECRET": "Notion connector client secret",
    "HACHI_OAUTH_GITHUB_CLIENT_ID": "GitHub connector client ID",
    "HACHI_OAUTH_GITHUB_CLIENT_SECRET": "GitHub connector client secret",
    "telegram_bot_token": "Telegram bot token",
    "tavily_api_key": "Tavily web search API key",
    "META_WHATSAPP_TOKEN": "WhatsApp Meta access token",
    "META_WHATSAPP_PHONE_ID": "WhatsApp phone number ID",
    "TWILIO_ACCOUNT_SID": "Twilio account SID (WhatsApp optional)",
    "TWILIO_AUTH_TOKEN": "Twilio auth token (WhatsApp optional)",
    "HACHI_STT_API_KEY": "Speech-to-text API key",
    "HACHI_TTS_API_KEY": "Text-to-speech API key",
    "HACHI_SECRET_PASSPHRASE": "Passphrase for encrypted file secret store",
}


def _mask_secret(value: str) -> str:
    """Return a masked representation of a secret value.

    Shows first 4 and last 4 characters with ellipsis in between.
    For short values (< 8 chars), masks everything.
    """
    if len(value) >= 8:
        return f"{value[:4]}…{value[-4:]}"
    return "****"


def _get_vault() -> CredentialVault:
    """Instantiate a CredentialVault using the default backing store."""
    return CredentialVault()


# -- hachi set KEY=value [KEY2=value2 ...] ------------------------------------


def cred_set(
    pairs: list[str] = typer.Argument(  # noqa: B008
        ...,
        metavar="KEY=value",
        help="One or more KEY=value pairs to store in the credential vault.",
    ),
) -> None:
    """Store one or more named credentials in the secure vault.

    Each argument must be in KEY=value form.  The key is validated against
    KNOWN_CREDENTIAL_KEYS; unknown keys are accepted with a warning.

    Example::

        hachi set ANTHROPIC_API_KEY=sk-abc123 tavily_api_key=tv-xyz
    """
    from rich.table import Table

    vault = _get_vault()
    table = Table(show_header=False, box=None, padding=(0, 1))

    for pair in pairs:
        if "=" not in pair:
            console.print(
                f"[red]Error:[/red] {pair!r} is not a KEY=value pair. "
                "Each argument must contain '='."
            )
            raise typer.Exit(1)

        key, value = pair.split("=", 1)
        key = key.strip()
        value = value.strip()

        if not key:
            console.print("[red]Error:[/red] Empty key in argument. Provide KEY=value.")
            raise typer.Exit(1)

        if key not in KNOWN_CREDENTIAL_KEYS:
            console.print(f"[yellow]Warning:[/yellow] unknown key {key!r}. Storing it anyway.")

        vault.set_token(key, value)
        table.add_row("[green]Saved:[/green]", f"[cyan]{key}[/cyan]")

    console.print(table)


# -- hachi get KEY ------------------------------------------------------------


def cred_get(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to retrieve."),
) -> None:
    """Retrieve a credential from the vault and print it masked.

    The full value is NEVER printed.  Use this to confirm a key is set
    without exposing it in terminal history.
    """
    vault = _get_vault()
    value: str | None = None
    try:
        value = vault.get_token(key)
    except Exception:
        value = None

    if value is None:
        console.print(f"[yellow]{key}[/yellow]: [dim]\\[not set][/dim]")
    else:
        console.print(f"[cyan]{key}[/cyan]: {_mask_secret(value)}")


# -- hachi list-keys ----------------------------------------------------------


def cred_list_keys() -> None:
    """List all known credential keys with their current status.

    Checks the vault first, then falls back to environment variables.
    Extra vault keys not in the built-in schema are appended at the bottom.
    """
    from rich.table import Table

    vault = _get_vault()

    # Collect vault metadata to detect extra keys
    try:
        vault_meta = vault.list_token_metadata()
        vault_keys_present: set[str] = {m["name"] for m in vault_meta}
    except Exception:
        vault_keys_present = set()

    table = Table(title="Credential Keys", show_header=True, header_style="bold")
    table.add_column("Key", style="cyan", no_wrap=True)
    table.add_column("Description")
    table.add_column("Status")

    shown: set[str] = set()

    for key, description in KNOWN_CREDENTIAL_KEYS.items():
        shown.add(key)
        # Check vault first
        vault_has: bool = key in vault_keys_present
        env_has: bool = read_env(key) is not None

        if vault_has:
            status = "[green]SET (vault)[/green]"
        elif env_has:
            status = "[yellow]SET (env)[/yellow]"
        else:
            status = "[dim]not set[/dim]"

        table.add_row(key, description, status)

    # Append any extra vault keys not already in KNOWN_CREDENTIAL_KEYS
    extra_keys = vault_keys_present - shown
    for key in sorted(extra_keys):
        table.add_row(key, "[dim](custom)[/dim]", "[green]SET (vault)[/green]")

    console.print(table)


# -- hachi unset KEY ----------------------------------------------------------


def cred_unset(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to remove."),
) -> None:
    """Remove a credential from the vault.

    If an environment variable of the same name is still set in the current
    shell session, a warning is printed because the env var will continue to
    shadow any future vault writes until the shell is restarted.
    """
    vault = _get_vault()
    try:
        vault.delete_token(key)
        console.print(f"[green]Removed:[/green] [cyan]{key}[/cyan]")
    except Exception as exc:
        console.print(f"[yellow]Warning:[/yellow] could not remove {key!r} from vault: {exc}")

    if read_env(key) is not None:
        console.print(
            f"[yellow]Note:[/yellow] environment variable [cyan]{key}[/cyan] is still set "
            "in the current shell session and will continue to shadow the vault entry "
            "until you restart your shell or unset it manually."
        )


# -- keys sub-app aliases (hachi keys set/get/list/unset) ---------------------


@keys_app.command(name="set")
def keys_set(
    pairs: list[str] = typer.Argument(  # noqa: B008
        ...,
        metavar="KEY=value",
        help="One or more KEY=value pairs to store in the credential vault.",
    ),
) -> None:
    """Store one or more named credentials (alias of ``hachi set``)."""
    cred_set(pairs)


@keys_app.command(name="get")
def keys_get(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to retrieve."),
) -> None:
    """Retrieve a masked credential value (alias of ``hachi get``)."""
    cred_get(key)


@keys_app.command(name="list")
def keys_list() -> None:
    """List all credential keys and their status (alias of ``hachi list-keys``)."""
    cred_list_keys()


@keys_app.command(name="unset")
def keys_unset(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to remove."),
) -> None:
    """Remove a credential from the vault (alias of ``hachi unset``)."""
    cred_unset(key)


def register(app: typer.Typer) -> None:
    """Add the credentials commands to the CLI app."""
    app.command(name="set")(cred_set)
    app.command(name="get")(cred_get)
    app.command(name="list-keys")(cred_list_keys)
    app.command(name="unset")(cred_unset)
