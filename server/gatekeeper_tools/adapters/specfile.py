"""A YAML or JSON file named by an app's `entry`, read with line numbers so each route points at its own lines."""

import yaml

from gatekeeper_tools.adapters.base import AppCheckout
from gatekeeper_tools.model import RefusalCode, Refused


def open_entry(app: AppCheckout, adapter_id: str, what: str) -> tuple[str, object, yaml.Node]:
	"""The file's path relative to the app dir, its data, and its node tree. Refuses a missing, outside or unparsable file."""
	if not app.entry:
		raise Refused(RefusalCode.not_configured, f"{adapter_id} needs entry: {what}, relative to the app dir")
	path = (app.dir / app.entry).resolve()
	if not path.is_relative_to(app.dir.resolve()):
		raise Refused(RefusalCode.bad_config, f"{adapter_id} entry {app.entry} is outside the app dir {app.dir}")
	if not path.is_file():
		raise Refused(RefusalCode.not_found, f"{adapter_id} entry {app.entry} is not a file in {app.dir}")
	text = path.read_text()
	try:
		data, root = yaml.safe_load(text), yaml.compose(text, Loader=yaml.SafeLoader)
	except yaml.YAMLError as e:
		raise Refused(RefusalCode.bad_input, f"{app.entry} does not parse: {e}") from None
	return path.relative_to(app.dir.resolve()).as_posix(), data, root


def item(node: yaml.Node, key: str | int) -> tuple[yaml.Node, yaml.Node]:
	"""The key and value nodes of a mapping entry, or a sequence element as both."""
	if isinstance(node, yaml.SequenceNode):
		return node.value[key], node.value[key]
	return next((k, v) for k, v in node.value if k.value == key)


def lines(first: yaml.Node, last: yaml.Node) -> tuple[int, int]:
	"""1-based lines from the start of `first` to the end of `last`. A block collection's own end mark sits at the next
	token, so the end comes from its last scalar."""
	while isinstance(last, yaml.MappingNode | yaml.SequenceNode) and last.value:
		last = last.value[-1][1] if isinstance(last, yaml.MappingNode) else last.value[-1]
	end = last.end_mark
	return first.start_mark.line + 1, max(first.start_mark.line + 1, end.line + (1 if end.column else 0))
