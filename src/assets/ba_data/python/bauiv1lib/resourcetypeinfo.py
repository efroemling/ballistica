# Released under the MIT License. See LICENSE for details.
#
"""Provides a window which shows info about resource types."""

from typing import override, TYPE_CHECKING, assert_never

from bauiv1lib import _classicassets
from bauiv1lib import _classiccatalogassets
from bauiv1lib.popup import PopupWindow
from bauiv1lib.docui._layout import scale_like_windows
import bauiv1 as bui

if TYPE_CHECKING:
    from typing import Literal


class ResourceTypeInfoWindow(PopupWindow):
    """Popup window providing info about resource types."""

    def __init__(
        self,
        resource_type: Literal['tickets', 'tokens', 'trophies', 'xp'],
        origin_widget: bui.Widget,
    ):
        assert bui.app.classic is not None

        self._uiopenstate = bui.UIOpenState(f'resourcetypeinfo{resource_type}')

        # Tuned at small ui-scale; medium and large keep that proportion
        # to doc-ui windows.
        scale = scale_like_windows(1.8)
        self._transitioning_out = False
        self._width = 570
        self._height = 400
        self._get_tokens_button: bui.Widget | None = None
        self._idprefix = bui.app.ui_v1.new_id_prefix('resourcetypeinfo')
        bg_color = (0.5, 0.4, 0.6)
        super().__init__(
            size=(self._width, self._height),
            toolbar_visibility='inherit',
            scale=scale,
            bg_color=bg_color,
            position=origin_widget.get_screen_space_center(),
            edge_buffer_scale=4.0,
        )
        self._cancel_button = bui.buttonwidget(
            parent=self.root_widget,
            id=f'{self._idprefix}|cancel',
            position=(40, self._height - 40),
            size=(50, 50),
            scale=0.7,
            color=bg_color,
            on_activate_call=self._on_cancel_press,
            autoselect=True,
            label=bui.SpecialChar.CLOSE.value,
            textcolor=(1, 1, 1),
        )

        yoffs = self._height - 145

        max_rdesc_height = 160

        rdesc: bui.Lstr | bui.LangStr | str

        if resource_type == 'tickets':
            yoffs -= 20
            rdesc = (
                _classicassets.strings.resource_type_info.tickets_description
            )
            tex = _classiccatalogassets.textures.tickets.get()
        elif resource_type == 'tokens':
            rdesc = _classicassets.strings.resource_type_info.tokens_description
            tex = _classiccatalogassets.textures.coin.get()
            bwidth = 200
            bheight = 50

            # Show 'Get Tokens' button if we don't have a gold pass
            # (in case a user doesn't notice the '+' button or we have
            # it disabled for some reason).
            if not bui.app.classic.gold_pass:
                self._get_tokens_button = bui.buttonwidget(
                    parent=self.root_widget,
                    id=f'{self._idprefix}|gettokens',
                    position=(
                        self._width * 0.5 - bwidth * 0.5,
                        yoffs - 15.0 - bheight - max_rdesc_height,
                    ),
                    color=bg_color,
                    textcolor=(0.8, 0.8, 0.8),
                    label=_classicassets.strings.resource_type_info.get_tokens,
                    size=(bwidth, bheight),
                    autoselect=True,
                    on_activate_call=bui.WeakCallStrict(
                        self._on_get_tokens_press
                    ),
                )

        elif resource_type == 'trophies':
            rdesc = 'TODO: Will show trophies & league rankings.'
            tex = _classicassets.textures.cross_out.get()
        elif resource_type == 'xp':
            rdesc = 'TODO: Will describe xp/levels.'
            tex = _classicassets.textures.cross_out.get()
        else:
            assert_never(resource_type)

        imgsize = 100.0
        bui.imagewidget(
            parent=self.root_widget,
            position=(self._width * 0.5 - imgsize * 0.5, yoffs + 5.0),
            size=(imgsize, imgsize),
            texture=tex,
        )

        bui.textwidget(
            parent=self.root_widget,
            h_align='center',
            v_align='top',
            size=(0, 0),
            maxwidth=self._width * 0.8,
            max_height=max_rdesc_height,
            position=(self._width * 0.5, yoffs - 5.0),
            text=rdesc,
            scale=0.8,
        )

    def _on_get_tokens_press(self) -> None:
        from bauiv1lib.gettokens import show_get_tokens_window

        self._transition_out()
        show_get_tokens_window(
            origin_widget=bui.existing(self._get_tokens_button)
        )

    def _on_cancel_press(self) -> None:
        self._transition_out()

    def _transition_out(self) -> None:
        if not self._transitioning_out:
            self._transitioning_out = True
            bui.containerwidget(edit=self.root_widget, transition='out_scale')

    @override
    def on_popup_cancel(self) -> None:
        bui.play_swish()
        self._transition_out()
