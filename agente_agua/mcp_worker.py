"""Executor isolado do túnel, utilizando o ambiente Python isolado da ponte."""
import sys
from ponte_mcp import Bridge

if __name__ == "__main__":
    if len(sys.argv) != 2: sys.exit(2)
    Bridge().execute(sys.argv[1])
