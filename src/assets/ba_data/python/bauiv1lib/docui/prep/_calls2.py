# Released under the MIT License. See LICENSE for details.
#
"""Prep functionality for our UI.

We do all layout math and bake out partial ui calls in a background
thread so there's as little work to do in the ui thread as possible.
"""

from functools import partial
from typing import TYPE_CHECKING, assert_never

from efro.dataclassio import dataclass_to_json
import bacommon.docui.v2 as dui2
import bauiv1 as bui
from bauiv1lib import _commonassets

from bauiv1lib.docui._debugdraw import DebugDrawKind, wants_debug_draw
from bauiv1lib.docui.prep._types import (
    AnimTargetKind,
    AnimTargetPrep,
    DecorationPrep,
    MenuPrep,
    NO_WRAP,
    PopupTextPrep,
)
from bauiv1lib.docui.prep._depiction import prep_depiction
from bauiv1lib.docui.prep._rowtext import wrapped_text

if TYPE_CHECKING:
    from bacommon.assetpackage import ApverNum

    from typing import Any, Callable, Literal

    from bacommon.langstr import LangStrSpec
    from bacommon.assetspec import TextureSpec, MeshSpec
    from bauiv1lib.docui._host import DocUIPageHost
    from bauiv1lib.docui.prep._types import WrapOverride


def _native(
    lstr: 'LangStrSpec | int',
    packages: list[ApverNum],
    *,
    wrap: WrapOverride | None = None,
) -> bui.LangStr:
    """Native handle bound against a payload's package list.

    ``wrap``, if given, overrides the string's own wrap hints.

    Accepts the folded index form only to reject it: indices are
    unfolded during resolve (``_resolve.deindex_langstrs``), so one
    reaching render means that step was skipped or failed. Stating the
    assumption here beats every call site assuming it silently.
    """
    if isinstance(lstr, int):
        raise RuntimeError(
            f'Unfolded language-string index {lstr} reached render; the'
            f' page was not resolved, or unfolding failed.'
        )
    return bui.LangStr(dataclass_to_json(lstr), packages=packages, wrap=wrap)


def _white() -> str:
    """Qualified engine name for the plain white texture."""
    return _refstr(_commonassets.textures.white)


def _refstr(ref: 'TextureSpec | MeshSpec | int') -> str:
    """Qualified engine name for a typed asset ref.

    Delegates so the un-de-indexed-index check lives in exactly one
    place. This was previously typed ``Any``, which meant a widened
    asset-slot type could pass an integer straight through to the
    renderer without mypy noticing -- the sibling in ``_calls`` caught
    it, this one did not.
    """
    # Safe up-call: _calls only imports us from inside functions, so by
    # the time this runs it is fully imported.
    # pylint: disable-next=cyclic-import
    from bauiv1lib.docui.prep._calls import refstr

    return refstr(ref)


def prep_decorations(
    decorations: list[dui2.Decoration],
    center_x: float,
    center_y: float,
    scale: float,
    tdelay: float | None,
    *,
    packages: list[ApverNum],
    highlight: bool,
    out_decoration_preps: list[DecorationPrep],
) -> None:
    """Prep appropriate decoration types for a list of decorations."""
    for decoration in decorations:
        dectypeid = decoration.get_type_id()
        if dectypeid is dui2.DecorationTypeID.UNKNOWN:
            if bui.do_once():
                bui.uilog.exception(
                    'DocUI receieved unknown decoration;'
                    ' this is likely a server error.'
                )
        elif dectypeid is dui2.DecorationTypeID.TEXT:
            assert isinstance(decoration, dui2.Text)
            prep_text(
                decoration,
                (center_x, center_y),
                scale,
                tdelay,
                out_decoration_preps,
                packages=packages,
                highlight=highlight,
            )

        elif dectypeid is dui2.DecorationTypeID.IMAGE:
            assert isinstance(decoration, dui2.Image)
            prep_image(
                decoration,
                (center_x, center_y),
                scale,
                tdelay,
                out_decoration_preps,
                highlight=highlight,
            )
        elif dectypeid is dui2.DecorationTypeID.DEPICTION:
            assert isinstance(decoration, dui2.Depiction)
            prep_depiction(
                decoration,
                (center_x, center_y),
                scale,
                tdelay,
                out_decoration_preps,
                highlight=highlight,
                suffix=(
                    None
                    if decoration.suffix is None
                    else _native(decoration.suffix, packages).evaluate()
                ),
            )
        else:
            assert_never(dectypeid)


def _debug_rect(
    position: tuple[float, float],
    size: tuple[float, float],
    color: tuple[float, float, float],
    fill_opacity: float,
    *,
    opacity: float | None = None,
    edge_width: float | None = None,
    info: str | None = None,
    info_anchor: Literal[
        'top_left', 'top_right', 'right', 'bottom_left'
    ] = 'top_left',
) -> DecorationPrep:
    """A translucent outlined rect, for showing bounds in development.

    Drawn in front of everything (scroll fades included); see
    :func:`bauiv1.debugrectwidget`. Its outline's ``opacity`` defaults
    to 4x its fill's.
    """
    return DecorationPrep(
        call=partial(
            bui.debugrectwidget,
            position=position,
            size=size,
            color=color,
            opacity=(
                min(1.0, 4.0 * fill_opacity) if opacity is None else opacity
            ),
            fill_opacity=fill_opacity,
            edge_width=edge_width,
            info=info,
            info_anchor=info_anchor,
        ),
        textures={},
        meshes={},
        highlight=False,
    )


def prep_text(
    text: dui2.Text,
    bcenter: tuple[float, float],
    bscale: float,
    tdelay: float | None,
    out_decoration_preps: list[DecorationPrep],
    *,
    packages: list[ApverNum],
    highlight: bool,
) -> None:
    """Prep decorations for text."""
    # pylint: disable=too-many-branches
    xoffs = bcenter[0] + text.position[0] * bscale
    yoffs = bcenter[1] + text.position[1] * bscale

    if text.h_align is dui2.HAlign.LEFT:
        h_align = 'left'
    elif text.h_align is dui2.HAlign.CENTER:
        h_align = 'center'
    elif text.h_align is dui2.HAlign.RIGHT:
        h_align = 'right'
    else:
        assert_never(text.h_align)

    if text.v_align is dui2.VAlign.TOP:
        v_align = 'top'
    elif text.v_align is dui2.VAlign.CENTER:
        v_align = 'center'
    elif text.v_align is dui2.VAlign.BOTTOM:
        v_align = 'bottom'
    else:
        assert_never(text.v_align)

    if text.image_left is not None or text.image_right is not None:
        _prep_text_with_images(
            text,
            (xoffs, yoffs),
            bscale,
            tdelay,
            out_decoration_preps,
            packages=packages,
            highlight=highlight,
        )
    else:
        out_decoration_preps.append(
            DecorationPrep(
                call=partial(
                    bui.textwidget,
                    position=(xoffs, yoffs),
                    scale=text.scale * bscale,
                    maxwidth=text.size[0] * bscale,
                    max_height=text.size[1] * bscale,
                    flatness=text.flatness,
                    shadow=text.shadow,
                    h_align=h_align,
                    v_align=v_align,
                    size=(0, 0),
                    color=text.color,
                    text=_native(text.text, packages),
                    literal=True,
                    big=text.big,
                    transition_delay=tdelay,
                    transition_type='scale',
                    depth_range=text.depth_range,
                ),
                textures={},
                meshes={},
                highlight=highlight and text.highlight,
                anim=(
                    None
                    if text.anim_id is None
                    else AnimTargetPrep(
                        anim_id=text.anim_id,
                        kind=AnimTargetKind.TEXT,
                        position=(xoffs, yoffs),
                        scale=text.scale * bscale,
                        opacity=1.0 if text.color is None else text.color[3],
                        color=None if text.color is None else text.color[:3],
                    )
                ),
            )
        )
    # Draw square around max width/height in debug mode.
    if wants_debug_draw(text.debug, DebugDrawKind.DECORATIONS):
        mwfull = bscale * text.size[0]
        mhfull = bscale * text.size[1]

        if text.h_align is dui2.HAlign.LEFT:
            mwxoffs = xoffs
        elif text.h_align is dui2.HAlign.CENTER:
            mwxoffs = xoffs - mwfull * 0.5
        elif text.h_align is dui2.HAlign.RIGHT:
            mwxoffs = xoffs - mwfull
        else:
            assert_never(text.h_align)

        if text.v_align is dui2.VAlign.TOP:
            mwyoffs = yoffs - mhfull
        elif text.v_align is dui2.VAlign.CENTER:
            mwyoffs = yoffs - mhfull * 0.5
        elif text.v_align is dui2.VAlign.BOTTOM:
            mwyoffs = yoffs
        else:
            assert_never(text.v_align)

        out_decoration_preps.append(
            _debug_rect((mwxoffs, mwyoffs), (mwfull, mhfull), (1, 0, 0), 0.2)
        )


def _text_image_box(img: dui2.TextImage) -> tuple[float, float]:
    """An end image's layout box (size less insets), in text units.

    This is the box layout uses; the full image still draws around it.
    """
    left, bottom, right, top = img.insets
    return (
        img.size[0] * (1.0 - left - right),
        img.size[1] * (1.0 - bottom - top),
    )


def _text_image_footprint(img: dui2.TextImage | None) -> float:
    """Width an end image adds to its text's unit, in text units."""
    return 0.0 if img is None else _text_image_box(img)[0]


def _place_text_unit(
    text: dui2.Text,
    anchor: tuple[float, float],
    bscale: float,
    textw: float,
    texth: float,
) -> tuple[float, float, float]:
    """Fit and align a text-with-images unit.

    Returns the unit's left edge, its vertical center, and the final
    text-units-to-screen scale.
    """
    left = text.image_left
    right = text.image_right
    unitw = _text_image_footprint(left) + textw + _text_image_footprint(right)
    unith = max(
        texth,
        0.0 if left is None else _text_image_box(left)[1],
        0.0 if right is None else _text_image_box(right)[1],
    )

    # Text units to screen units; then shrink to fit. A zero box
    # dimension means unconstrained, as for plain text.
    scale = text.scale * bscale
    maxw = text.size[0] * bscale
    maxh = text.size[1] * bscale
    if 0.0 < maxw < unitw * scale:
        scale = maxw / unitw
    if 0.0 < maxh < unith * scale:
        scale = min(scale, maxh / unith)

    width = unitw * scale
    if text.h_align is dui2.HAlign.LEFT:
        minx = anchor[0]
    elif text.h_align is dui2.HAlign.CENTER:
        minx = anchor[0] - width * 0.5
    elif text.h_align is dui2.HAlign.RIGHT:
        minx = anchor[0] - width
    else:
        assert_never(text.h_align)

    height = unith * scale
    if text.v_align is dui2.VAlign.TOP:
        centery = anchor[1] - height * 0.5
    elif text.v_align is dui2.VAlign.CENTER:
        centery = anchor[1]
    elif text.v_align is dui2.VAlign.BOTTOM:
        centery = anchor[1] + height * 0.5
    else:
        assert_never(text.v_align)

    return minx, centery, scale


def _prep_text_with_images(
    text: dui2.Text,
    anchor: tuple[float, float],
    bscale: float,
    tdelay: float | None,
    out_decoration_preps: list[DecorationPrep],
    *,
    packages: list[ApverNum],
    highlight: bool,
) -> None:
    """Prep a text and its end images as one measured, fitted unit.

    The unit -- left image, text, right image -- is measured in text
    units, shrunk (never grown) to fit the text's size box on each
    constrained axis, then placed at the anchor by the text's own
    alignment. Everything is done here so the text widget itself needs
    no maxwidth handling (it would shrink the text alone and strand the
    images).
    """
    lstr = _native(text.text, packages)
    evaluated = lstr.evaluate()
    textw = bui.get_string_width(evaluated, suppress_warning=True, big=text.big)

    left = text.image_left
    right = text.image_right
    leftw = _text_image_footprint(left)
    minx, centery, scale = _place_text_unit(
        text,
        anchor,
        bscale,
        textw,
        bui.get_string_height(evaluated, suppress_warning=True),
    )

    highlight = highlight and text.highlight

    out_decoration_preps.append(
        DecorationPrep(
            call=partial(
                bui.textwidget,
                position=(minx + leftw * scale, centery),
                scale=scale,
                flatness=text.flatness,
                shadow=text.shadow,
                h_align='left',
                v_align='center',
                size=(0, 0),
                color=text.color,
                text=lstr,
                literal=True,
                big=text.big,
                transition_delay=tdelay,
                transition_type='scale',
                depth_range=text.depth_range,
            ),
            textures={},
            meshes={},
            highlight=highlight,
            # The text and its images all animate as the text's id
            # (each piece about its own center).
            anim=(
                None
                if text.anim_id is None
                else AnimTargetPrep(
                    anim_id=text.anim_id,
                    kind=AnimTargetKind.TEXT,
                    position=(minx + leftw * scale, centery),
                    scale=scale,
                    opacity=1.0 if text.color is None else text.color[3],
                    color=None if text.color is None else text.color[:3],
                )
            ),
        )
    )

    # Place each image's layout box: the left one at the unit's outer
    # left edge, the right one just past the text, both centered on the
    # line. The full image then draws around that box, shifted by its
    # purely visual offset.
    for img, boxx in (
        (left, minx),
        (right, minx + (leftw + textw) * scale),
    ):
        if img is None:
            continue
        boxy = centery - _text_image_box(img)[1] * scale * 0.5
        imgpos = (
            boxx + (img.offset[0] - img.insets[0] * img.size[0]) * scale,
            boxy + (img.offset[1] - img.insets[1] * img.size[1]) * scale,
        )
        imgsize = (img.size[0] * scale, img.size[1] * scale)
        imgopacity = 1.0 if img.color is None else img.color[3]
        out_decoration_preps.append(
            DecorationPrep(
                call=partial(
                    bui.imagewidget,
                    position=imgpos,
                    size=imgsize,
                    color=None if img.color is None else img.color[:3],
                    opacity=imgopacity,
                    transition_delay=tdelay,
                    transition_type='scale',
                    depth_range=text.depth_range,
                ),
                textures={'texture': _refstr(img.texture)},
                meshes={},
                highlight=highlight,
                anim=(
                    None
                    if text.anim_id is None
                    else AnimTargetPrep(
                        anim_id=text.anim_id,
                        kind=AnimTargetKind.IMAGE,
                        position=imgpos,
                        size=imgsize,
                        opacity=imgopacity,
                    )
                ),
            )
        )


def prep_image(
    image: dui2.Image,
    bcenter: tuple[float, float],
    bscale: float,
    tdelay: float | None,
    out_decoration_preps: list[DecorationPrep],
    *,
    highlight: bool,
) -> None:
    """Prep decorations for an image."""
    xoffs = bcenter[0] + image.position[0] * bscale
    yoffs = bcenter[1] + image.position[1] * bscale

    widthfull = bscale * image.size[0]
    heightfull = bscale * image.size[1]

    if image.h_align is dui2.HAlign.LEFT:
        xoffsfin = xoffs
    elif image.h_align is dui2.HAlign.CENTER:
        xoffsfin = xoffs - widthfull * 0.5
    elif image.h_align is dui2.HAlign.RIGHT:
        xoffsfin = xoffs - widthfull
    else:
        assert_never(image.h_align)

    if image.v_align is dui2.VAlign.TOP:
        yoffsfin = yoffs - heightfull
    elif image.v_align is dui2.VAlign.CENTER:
        yoffsfin = yoffs - heightfull * 0.5
    elif image.v_align is dui2.VAlign.BOTTOM:
        yoffsfin = yoffs
    else:
        assert_never(image.v_align)

    textures: dict[str, str] = {'texture': _refstr(image.texture)}
    if image.tint_texture is not None:
        textures['tint_texture'] = _refstr(image.tint_texture)
    if image.mask_texture is not None:
        textures['mask_texture'] = _refstr(image.mask_texture)

    meshes: dict[str, str] = {}
    if image.mesh_opaque is not None:
        meshes['mesh_opaque'] = _refstr(image.mesh_opaque)
    if image.mesh_transparent is not None:
        meshes['mesh_transparent'] = _refstr(image.mesh_transparent)

    # 9-patch borders are in the image's own units, so they scale with
    # its size.
    npatch = image.nine_patch
    out_decoration_preps.append(
        DecorationPrep(
            call=partial(
                bui.imagewidget,
                position=(xoffsfin, yoffsfin),
                size=(widthfull, heightfull),
                color=None if image.color is None else image.color[:3],
                opacity=1.0 if image.color is None else image.color[3],
                tint_color=image.tint_color,
                tint2_color=image.tint2_color,
                tint3_color=image.tint3_color,
                nine_patch_insets=None if npatch is None else npatch.insets,
                nine_patch_borders=(
                    None
                    if npatch is None
                    else tuple(b * bscale for b in npatch.borders)
                ),
                nine_patch_tile=(
                    None if npatch is None else (npatch.tile_h, npatch.tile_v)
                ),
                transition_delay=tdelay,
                transition_type='scale',
                depth_range=image.depth_range,
            ),
            textures=textures,
            meshes=meshes,
            highlight=highlight and image.highlight,
            anim=(
                None
                if image.anim_id is None
                else AnimTargetPrep(
                    anim_id=image.anim_id,
                    kind=AnimTargetKind.IMAGE,
                    position=(xoffsfin, yoffsfin),
                    size=(widthfull, heightfull),
                    opacity=1.0 if image.color is None else image.color[3],
                )
            ),
        )
    )

    # Show the box in debug mode. Worth having separately from the art:
    # a texture with a transparent margin draws smaller than its bounds.
    if wants_debug_draw(image.debug, DebugDrawKind.DECORATIONS):
        out_decoration_preps.append(
            _debug_rect(
                (xoffsfin, yoffsfin), (widthfull, heightfull), (0, 1, 0), 0.2
            )
        )


def prep_row_debug(
    size: tuple[float, float],
    pos: tuple[float, float],
    tdelay: float | None,
    out_decoration_preps: list[DecorationPrep],
) -> None:
    """Prep debug decorations for a row."""
    del tdelay  # (Debug rects simply appear.)

    # (Exact bounds: edges draw inside them, so rows butted up to each
    # other each show their own.)
    out_decoration_preps.append(_debug_rect(pos, size, (0, 0, 1.0), 0.1))


def _dnum(val: float) -> str:
    return f'{val:.4g}'


def prep_section_debug_rects(
    sec: dui2.Section,
    *,
    x: tuple[float, float],
    top: float,
    bottom: float,
    head: tuple[float, float],
    foot: tuple[float, float] | None,
    out_head: list[DecorationPrep],
    out_foot: list[DecorationPrep],
) -> None:
    """Prep a section's debug rects: itself, its heading and its note.

    ``x`` is the rects' left and right; the rest are (top, bottom) y
    values. The heading's rect goes in ``out_head``, and the note's and
    then the section's in ``out_foot``.

    :meta private:
    """
    left, right = x
    pads = (
        ''
        if sec.backing is None
        else (
            f', pad t{_dnum(sec.backing.padding_top)}'
            f' b{_dnum(sec.backing.padding_bottom)}'
        )
    )
    spacing = (
        f', spacing t{_dnum(sec.spacing_top)} b{_dnum(sec.spacing_bottom)}'
        if sec.spacing_top or sec.spacing_bottom
        else ''
    )

    def _part(
        rect: tuple[float, float] | None,
        kind: str,
        color: tuple[float, float, float],
        out: list[DecorationPrep],
        anchor: Literal['top_left', 'bottom_left'],
    ) -> None:
        if rect is None or rect[0] - rect[1] <= 0.0:
            return
        out.append(
            _debug_rect(
                (left, rect[1]),
                (right - left, rect[0] - rect[1]),
                color,
                0.12,
                opacity=0.8,
                info=f'{kind} {_dnum(rect[0] - rect[1])}',
                info_anchor=anchor,
            )
        )

    _part(head, 'head', (0.0, 0.85, 0.85), out_head, 'top_left')
    _part(foot, 'foot', (0.85, 0.3, 1.0), out_foot, 'bottom_left')
    # (After the others, so its thinner outline frames theirs.)
    out_foot.append(
        _debug_rect(
            (left, bottom),
            (right - left, top - bottom),
            (1.0, 0.7, 0.0),
            0.04,
            opacity=0.9,
            edge_width=1.5,
            info=f'section {_dnum(top - bottom)}{pads}{spacing}',
            info_anchor='right',
        )
    )


def _backing_imagewidget(
    *,
    parent: bui.Widget,
    texture: bui.Texture,
    position: tuple[float, float],
    size: tuple[float, float],
    color: tuple[float, float, float],
    opacity: float,
    transition_delay: float | None,
) -> bui.Widget:
    """An image widget drawn behind everything else on its page.

    The page's container gives its children a single shared depth
    slice, where a card's opaque contents would depth-fight it.
    """
    img = bui.imagewidget(
        parent=parent,
        texture=texture,
        position=position,
        size=size,
        color=color,
        opacity=opacity,
        transition_delay=transition_delay,
        transition_type='scale',
    )
    bui.widget(edit=img, draw_behind=True)
    return img


def prep_section_backing(
    size: tuple[float, float],
    pos: tuple[float, float],
    *,
    color: tuple[float, float, float, float],
    texture: TextureSpec | int | None,
    tdelay: float | None,
    out_decoration_preps: list[DecorationPrep],
) -> None:
    """Prep a section's backing: a tinted rect (or texture) behind it."""
    out_decoration_preps.append(
        DecorationPrep(
            call=partial(
                _backing_imagewidget,
                position=pos,
                size=size,
                color=color[:3],
                opacity=color[3],
                transition_delay=tdelay,
            ),
            textures={
                'texture': (_white() if texture is None else _refstr(texture))
            },
            meshes={},
            highlight=False,
        )
    )


def prep_row_debug_button(
    bsize: tuple[float, float],
    bcorner: tuple[float, float],
    tdelay: float | None,
    out_decoration_preps: list[DecorationPrep],
) -> None:
    """Prep debug decorations for a button."""
    del tdelay  # (Debug rects simply appear.)
    out_decoration_preps.append(
        _debug_rect((bcorner[0], bcorner[1]), bsize, (0.0, 0.0, 1), 0.15)
    )


def prep_button_debug(
    bsize: tuple[float, float],
    bcenter: tuple[float, float],
    tdelay: float | None,
    out_decoration_preps: list[DecorationPrep],
) -> None:
    """Prep debug decorations for a button."""
    del tdelay  # (Debug rects simply appear.)
    out_decoration_preps.append(
        _debug_rect(
            (bcenter[0] - bsize[0] * 0.5, bcenter[1] - bsize[1] * 0.5),
            bsize,
            (0, 1, 0),
            0.1,
        )
    )


def prep_menu(menu: dui2.Menu, packages: list[ApverNum]) -> MenuPrep:
    """Prep the menu a button with a menu action pops up."""
    labels = [_native(item.label, packages) for item in menu.items]

    # The menu sizes itself by measuring these on the logic thread when
    # it opens. Measuring here (we are in a background thread) gets any
    # lazy OS font loads they incur out of the way first.
    for label in labels:
        bui.get_string_width(label.evaluate(), suppress_warning=True)

    return MenuPrep(
        labels=labels,
        disabled=[item.disabled for item in menu.items],
        actions=[item.action for item in menu.items],
        popup_texts=[
            (
                prep_popup_text(item.action, packages)
                if isinstance(item.action, dui2.PopupText)
                else None
            )
            for item in menu.items
        ],
    )


#: Popup-text text scale, and the width it wraps to at that scale (in
#: the popup's own units; the popup itself scales per ui-scale).
POPUP_TEXT_SCALE = 0.8
_POPUP_TEXT_WRAP_WIDTH = 480.0

#: The tallest popup text gets (about 14 lines); anything taller is
#: squished to fit rather than growing the popup without bound.
_POPUP_TEXT_MAX_HEIGHT = 400.0


def prep_popup_text(
    action: dui2.PopupText, packages: list[ApverNum]
) -> PopupTextPrep:
    """Prep the text popup a button with a popup-text action shows."""

    def _nat(
        text: LangStrSpec | int, *, wrap: WrapOverride | None = None
    ) -> bui.LangStr:
        return _native(text, packages, wrap=wrap)

    # Index-form text reaching here is rejected by _native(), so it's
    # safe to hand wrapped_text() only the spec form.
    text = action.text
    if not isinstance(text, int):
        text = wrapped_text(
            text,
            maxwidth=_POPUP_TEXT_WRAP_WIDTH,
            scale=POPUP_TEXT_SCALE,
            native=_nat,
            where='popup-text',
        )

    # We do our own wrapping, so the string's own wrap hints must never
    # apply on top of it. Wrapped text comes back from wrapped_text()
    # as a hint-free literal, but time-varying text comes back as-is,
    # hints and all; this usage-site override turns them off for that
    # case, both for display and for our measuring below.
    native = _nat(text, wrap=NO_WRAP)
    flat = native.evaluate()
    width = bui.get_string_width(flat, suppress_warning=True) * POPUP_TEXT_SCALE
    height = (
        bui.get_string_height(flat, suppress_warning=True) * POPUP_TEXT_SCALE
    )

    # Text taller than our cap gets squished to fit it, which shrinks
    # it uniformly, so it needs proportionally less width too.
    if height > _POPUP_TEXT_MAX_HEIGHT:
        width *= _POPUP_TEXT_MAX_HEIGHT / height
        height = _POPUP_TEXT_MAX_HEIGHT

    return PopupTextPrep(text=native, width=width, height=height)


def set_start_button_color(
    color: tuple[float, float, float], root: bui.Widget
) -> None:
    """Root post-call: the color the root's start button takes.

    :meta private:
    """
    bui.containerwidget(edit=root, start_button_color=color)


def set_start_button(buttonid: str, root: bui.Widget) -> None:
    """Root post-call: make a button the root's start button.

    :meta private:
    """
    widget = bui.widget_by_id(buttonid)
    if widget:
        bui.containerwidget(edit=root, start_button=widget)


def set_selected_button(buttonid: str, root: bui.Widget) -> None:
    """Root post-call: select a button.

    (The window scrolls it into view once any restored scroll is
    applied; see ``PagePrep.selected_widget_id``.)

    :meta private:
    """
    del root  # Unused.
    widget = bui.widget_by_id(buttonid)
    if widget:
        widget.global_select()
