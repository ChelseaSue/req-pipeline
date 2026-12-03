from orchestrator.modules import changed_modules, module_of


def test_folder_is_module_and_root_files_are_not():
    roots = ["src"]
    assert module_of("src/button/button.c", roots) == "button"
    assert module_of("src/button/inc/button.h", roots) == "button"
    assert module_of("src/main.c", roots) is None
    assert module_of("docs/SRS.md", roots) is None
    assert module_of("src\led_ctrl\led_ctrl.c", roots) == "led_ctrl"


def test_layered_roots():
    roots = ["src/hal", "src/app"]
    assert module_of("src/hal/gpio/gpio.c", roots) == "gpio"
    assert module_of("src/hal/hal_common.h", roots) is None
    assert module_of("src/main.c", roots) is None


def test_changed_modules_dedup_sorted():
    files = ["src/led_ctrl/led_ctrl.c", "src/button/button.h", "src/button/button.c", "src/main.c", "Makefile"]
    assert changed_modules(files, ["src"]) == ["button", "led_ctrl"]
