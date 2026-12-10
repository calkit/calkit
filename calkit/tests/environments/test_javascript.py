import calkit.environments.javascript as javascript


def test_get_cmd_exe_line():
    # Only what cmd.exe would interpret, or splits on, is quoted
    for args, expected in [
        (["semver", "1.2.3", "-r", ">=1"], 'semver 1.2.3 -r ">=1"'),
        (
            ["C:\\Program Files\\x\\mmdc.cmd", "-i", "a b.mmd"],
            '"C:\\Program Files\\x\\mmdc.cmd" -i "a b.mmd"',
        ),
        (
            ["run", "a&b", "c|d", "(e)", "^f", ""],
            'run "a&b" "c|d" "(e)" "^f" ""',
        ),
        # Quotes are escaped, as are backslashes before them or the end
        (['say "hi"'], '"say \\"hi\\""'),
        (["dir\\ with\\"], '"dir\\ with\\\\"'),
    ]:
        assert javascript.get_cmd_exe_line(args) == expected
