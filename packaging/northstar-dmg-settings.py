application = defines["app"]  # noqa: F821
background = defines["background"]  # noqa: F821
volume_icon = defines["volume_icon"]  # noqa: F821

format = "UDZO"
filesystem = "HFS+"
files = [(application, "Northstar.app")]
symlinks = {"Applications": "/Applications"}
icon = volume_icon

window_rect = ((200, 200), (680, 420))
default_view = "icon-view"
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
show_icon_preview = False
include_icon_view_settings = True
include_list_view_settings = False

arrange_by = None
grid_offset = (0, 0)
grid_spacing = 100
scroll_position = (0, 0)
label_pos = "bottom"
text_size = 16
icon_size = 128
icon_locations = {
    "Northstar.app": (180, 260),
    "Applications": (500, 260),
}
