# Released under the MIT License. See LICENSE for details.
#
# Auto-generated; do not edit by hand.
"""Asset-package wrapper for ``a-0.batouchcontrolassets.261211`` (babase).

Art for the on-screen touch controls the engine draws on touchscreens -- the
action-button glyphs and backings and the movement arrows. Supplied to the
engine by whichever app-mode shows them (see babase.BaseAssetSet's
touch_controls group). Free of any single game's concepts beyond the four game
verbs on the buttons, so any app-mode can pin it without pulling in a game.
"""

# ba_meta require api 9
# ba_meta require asset-package 1828

# pylint: disable=useless-suppression
# pylint: disable=too-many-lines
# pylint: disable=too-few-public-methods, disallowed-name

from typing import TYPE_CHECKING

from bacommon.assetpackage import ApverNum

from babase import AssetGroup

# a-0.batouchcontrolassets.261211
_ASSET_PACKAGE = ApverNum(1828)

if TYPE_CHECKING:
    from babase import MeshHandle, TextureHandle

    class MeshesGroup:
        """
        ::

            Touch-control meshes: button backings and arrows.

            See source for the full asset list.
        """

        action_button_bottom: MeshHandle
        action_button_left: MeshHandle
        action_button_right: MeshHandle
        action_button_top: MeshHandle
        arrow_back: MeshHandle
        arrow_front: MeshHandle

    class TexturesGroup:
        """
        ::

            Touch-control textures: button glyphs and arrows.

            See source for the full asset list.
        """

        action_buttons: TextureHandle
        arrow: TextureHandle
        touch_arrows: TextureHandle
        touch_arrows_actions: TextureHandle

    #: The ``meshes`` group - 6 assets (``action_button_bottom``,
    #: ``action_button_left``, ``action_button_right``, ``action_button_top``,
    #: ``arrow_back``, and 1 more). Full list in source.
    meshes: MeshesGroup

    #: The ``textures`` group - 4 assets (``action_buttons``, ``arrow``,
    #: ``touch_arrows``, ``touch_arrows_actions``). Full list in source.
    textures: TexturesGroup

_TREE = {
    'meshes': {
        'action_button_bottom': 'm',
        'action_button_left': 'm',
        'action_button_right': 'm',
        'action_button_top': 'm',
        'arrow_back': 'm',
        'arrow_front': 'm',
    },
    'textures': {
        'action_buttons': 't',
        'arrow': 't',
        'touch_arrows': 't',
        'touch_arrows_actions': 't',
    },
}


if not TYPE_CHECKING:
    meshes = AssetGroup(_ASSET_PACKAGE, _TREE['meshes'], 'meshes')
    textures = AssetGroup(_ASSET_PACKAGE, _TREE['textures'], 'textures')
