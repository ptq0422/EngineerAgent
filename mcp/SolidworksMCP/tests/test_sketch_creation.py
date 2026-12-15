from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from solidworks_mcp.adapters.solidworks import sketch


def test_create_sketch_preserves_the_original_insert_failure():
    server_fault = RuntimeError("InsertSketch server fault")
    manager = SimpleNamespace(InsertSketch=Mock(side_effect=server_fault))
    adapter = SimpleNamespace(
        currentModel=SimpleNamespace(SketchManager=manager),
        currentSketchManager=None,
        currentSketch=None,
        _attempt=Mock(),
        _reset_sketch_entity_registry=Mock(),
        _handle_com_operation=lambda name, operation: operation(),
    )

    with patch.object(sketch, "_select_sketch_plane"):
        with pytest.raises(RuntimeError) as error:
            sketch._create_sketch_impl(adapter, "基准面8")

    assert error.value is server_fault
    manager.InsertSketch.assert_called_once_with(True)
    assert adapter.currentSketchManager is None
    assert adapter.currentSketch is None
    adapter._reset_sketch_entity_registry.assert_not_called()
