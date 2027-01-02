"""Set the game mode of a level to the B11 test character mode, and save the level.

Slice B11. Run headless through a one-line wrapper that sets sys.argv (``-ExecCmds`` splits on
commas and cannot carry paths with spaces):

    args: level_path        e.g. /Game/Maps/Chernarus_Cherno

Needs the ChernarusUE5 module built. The same can be done by hand: Window > World Settings >
Game Mode Override = ChernarusTestGameMode. Never run this on a project the user has open.
"""

import sys

import unreal

GAME_MODE = "/Script/ChernarusUE5.ChernarusTestGameMode"


def main(argv):
    if len(argv) != 1:
        unreal.log_error("usage: set_game_mode.py <level_path>")
        return False
    level = argv[0]
    mode_class = unreal.load_class(None, GAME_MODE)
    if mode_class is None:
        unreal.log_error(f"game mode class not found: {GAME_MODE} (is the module built?)")
        return False
    levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    if not levels.load_level(level):
        unreal.log_error(f"could not load level {level}")
        return False
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    settings = world.get_world_settings()
    settings.modify()
    settings.set_editor_property("default_game_mode", mode_class)
    if not levels.save_current_level():
        unreal.log_error("could not save the level")
        return False
    unreal.log(f"game mode of {level} is now {mode_class.get_name()}")
    return True


if __name__ == "__main__":
    ok = main(sys.argv[1:])
    unreal.log("RESULT PASS" if ok else "RESULT FAIL")
    if not ok:
        raise SystemExit("set_game_mode failed")
