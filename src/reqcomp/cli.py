# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Command-line entry point for ReqComp."""

import typer

from reqcomp.cli_data import register
from reqcomp.core.health import check_health

app = typer.Typer(no_args_is_help=True, add_completion=False)
register(app)


@app.callback()
def main() -> None:
    """Manage requirement context and traceability."""


@app.command()
def health() -> None:
    """Check the ReqComp runtime and report the configured data directory."""
    typer.echo(check_health().model_dump_json())
