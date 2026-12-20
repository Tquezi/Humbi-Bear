"""
run_task.py
-----------
Startet eine Aufgabe des Workflows. So braucht die Workflow-Datei für neue
Aufgaben nur noch einen Eintrag in der Auswahlliste.

  python run_task.py video [--song <id>] [--no-upload]
  python run_task.py casting
  python run_task.py brand-assets
  python run_task.py story [--episode ep002] [--no-upload]
"""

import sys


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    task, rest = sys.argv[1], sys.argv[2:]
    sys.argv = [sys.argv[0]] + rest
    if task == "video":
        import run_pipeline
        return run_pipeline.main()
    if task == "brand-assets":
        import make_brand
        return make_brand.main()
    if task == "casting":
        import make_casting
        return make_casting.main()
    if task == "story":
        import story_pipeline
        return story_pipeline.main()
    print(f"Unbekannte Aufgabe: {task}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
