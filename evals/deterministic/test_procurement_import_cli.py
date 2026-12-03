"""No-network checks for the offline import command's public error boundary."""
import pytest


def test_import_cli_rejects_invalid_private_config_without_leaking(tmp_path, capsys):
    from email_agent.procurement_import import main

    private = tmp_path / 'private.json'
    private.write_text('{"password":"fictional-secret","schema":"public"}')
    with pytest.raises(SystemExit) as error:
        main(['--source', str(tmp_path / 'absent.sqlite'), '--config', str(private)])
    assert error.value.code == 1
    result = capsys.readouterr()
    assert 'Import refused' in result.err
    assert 'fictional-secret' not in result.err + result.out
    assert not (tmp_path / 'absent.sqlite').exists()


def test_import_cli_refuses_malformed_config(tmp_path, capsys):
    from email_agent.procurement_import import main

    private = tmp_path / 'private.json'
    private.write_text('fictional-secret-not-json')
    with pytest.raises(SystemExit) as error:
        main(['--source', str(tmp_path / 'absent.sqlite'), '--config', str(private)])
    assert error.value.code == 1
    assert 'fictional-secret' not in capsys.readouterr().err
