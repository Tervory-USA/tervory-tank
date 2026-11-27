"""Start the task editor without Aider's unpatched architect-to-editor handoff."""


def main():
    from aider import coders
    from aider.main import main as aider_main

    # Aider uses this registry for initial selection and for subsequent mode changes.
    coders.__all__ = [coder for coder in coders.__all__ if coder is not coders.ArchitectCoder]
    return aider_main()


if __name__ == "__main__":
    raise SystemExit(main())
