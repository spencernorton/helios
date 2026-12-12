"""Connections from GTK children to the widgets that own them."""


def weak_callback(owner, callback):
    """Call an unbound function with the owner while it is alive.

    A child's native signal closure holding a bound method keeps the entire
    parent subtree alive after removal. Pass the owner separately so the
    callback itself never captures it.
    """
    # GTK can recreate a Python wrapper after a widget is parented.
    # A GObject weak reference follows the native instance across wrappers.
    owner_ref = owner.weak_ref()

    def invoke(*args):
        widget = owner_ref()
        if widget is not None:
            return callback(widget, *args)
        return False

    return invoke
