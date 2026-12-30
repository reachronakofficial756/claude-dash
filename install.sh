#!/bin/sh
# Claude Dash installer for macOS (and Linux).
#   curl -fsSL https://raw.githubusercontent.com/saiyam0211/claude-dash/main/install.sh | sh
set -eu

# Everything is inside main, so a half-downloaded script does nothing.
main() {
    source_url="${CLAUDE_DASH_SOURCE:-https://github.com/saiyam0211/claude-dash/archive/refs/heads/main.zip}"
    venv="$HOME/.claude-dash/venv"
    bin="$HOME/.local/bin"

    printf '\nInstalling Claude Dash\n\n'

    # On a new Mac, /usr/bin/python3 is only a stub until the command line tools are installed.
    python=$(command -v python3 || true)
    if [ "$(uname)" = "Darwin" ] && [ "$python" = "/usr/bin/python3" ] && ! xcode-select -p >/dev/null 2>&1; then
        python=""
    fi
    if [ -z "$python" ] || ! "$python" -c 'import sys, venv; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
        echo "Python 3.9 or newer is needed."
        echo "  macOS:  xcode-select --install    (or: brew install python)"
        echo "Then run this installer again."
        exit 1
    fi

    mkdir -p "$HOME/.claude-dash" "$bin"
    chmod 700 "$HOME/.claude-dash"
    [ -x "$venv/bin/python" ] || "$python" -m venv "$venv"
    echo "  Downloading..."
    "$venv/bin/python" -m pip install --quiet --upgrade pip
    "$venv/bin/python" -m pip install --quiet segno
    "$venv/bin/python" -m pip install --quiet --upgrade --force-reinstall --no-deps "$source_url"
    "$venv/bin/python" -m pip install --quiet pywebpush ||
        echo "  Phone notifications could not be installed. Everything else works."
    ln -sf "$venv/bin/claude-dash" "$bin/claude-dash"

    case ":$PATH:" in
        *":$bin:"*) ;;
        *)
            case "${SHELL:-}" in
                */zsh) profile="$HOME/.zshrc" ;;
                */bash) profile="$HOME/.bash_profile" ;;
                *) profile="$HOME/.profile" ;;
            esac
            printf '\n# Claude Dash\nexport PATH="$HOME/.local/bin:$PATH"\n' >>"$profile"
            echo "  Added $bin to your PATH in $profile. Open a new terminal to use claude-dash."
            ;;
    esac

    # The script arrives on standard input, so questions are read from the terminal.
    if (: </dev/tty) 2>/dev/null; then
        "$venv/bin/claude-dash" setup </dev/tty
    else
        "$venv/bin/claude-dash" setup --yes
    fi
}

main
