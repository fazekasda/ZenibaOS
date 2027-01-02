//! The module `draw`: the frame of the app in front.

use zeniba_py::Value;

use crate::py_module;

/// The bytes of a text that are drawn. The screen holds 53 characters of the
/// smallest size in a line.
const TEXT_MAX: usize = 256;

// `modules!` takes a module by its path, and `draw` is the name in Python.
#[allow(clippy::module_inception, reason = "named for the Python module")]
#[py_module(name = "draw")]
pub mod draw {
    //! Draws the screen of the app in front.

    use zeniba_draw::GLYPH_H;
    use zeniba_draw::frame::Frame as Pixels;
    use zeniba_draw::text::advance;
    use zeniba_py::bind::{Head, Py, Waits};
    use zeniba_py::handle::{Handle, NewHandle};
    use zeniba_py::{Error, Fault};

    use super::{TEXT_MAX, Value};
    use crate::process::{ProcessState, Wait};

    #[py_const]
    pub const BLACK: i32 = 0x0000;
    #[py_const]
    pub const WHITE: i32 = 0xFFFF;
    #[py_const]
    pub const RED: i32 = 0xF800;
    #[py_const]
    pub const GREEN: i32 = 0x07E0;
    #[py_const]
    pub const BLUE: i32 = 0x001F;
    #[py_const]
    pub const YELLOW: i32 = 0xFFE0;

    /// The screen of the app. There is one, however often `frame` is called.
    #[py_class(kind = 20, name = "Frame")]
    pub struct Frame;

    /// The colour of `red`, `green` and `blue`, each from 0 to 255.
    #[py_fn(returns = "int")]
    pub fn rgb(mut py: Py, red: i32, green: i32, blue: i32) -> Result<Value, Fault> {
        let [Ok(red), Ok(green), Ok(blue)] = [red, green, blue].map(u8::try_from) else {
            return Err(py.raise(Error::Raised(zeniba_py::object::VALUE_ERROR)));
        };
        let colour = u16::from(red >> 3) << 11 | u16::from(green >> 2) << 5 | u16::from(blue >> 3);
        py.value(i32::from(colour))
    }

    /// The screen, 320 by 240 pixels, or with `low` 160 by 120, each shown
    /// doubled. Waits until the app has it. Another `low` than before clears
    /// it to black, the same one leaves the picture. `OSError(EPERM)`,
    /// errno 1, in the background, and from a call to draw in `on_exit`
    /// while a page covers the screen.
    #[py_fn(finish = framed, keywords)]
    pub fn frame(
        mut py: Py,
        #[py(default = false)] low: bool,
    ) -> Result<Waits<(NewHandle<Frame>, Value)>, Fault> {
        if !py.ask_as::<ProcessState>()?.foreground {
            return Err(py.raise(Error::NotPermitted));
        }
        let handle = py.new_handle::<Frame>()?;
        let mut operation = 0;
        let handle = py.commit_open(handle, (), |state: &mut ProcessState, ()| {
            operation = state.new_operation();
            state.wait(Wait::Frame { operation });
            state.screen.open();
            Ok(state.new_object())
        })?;
        Ok(Waits::new(operation, (handle, Value::bool(low))))
    }

    #[py_finish]
    pub fn framed(
        mut py: Py,
        _outcome: Value,
        handle: NewHandle<Frame>,
        low: Value,
    ) -> Result<NewHandle<Frame>, Fault> {
        let low = low == Value::TRUE;
        let changes = held(&mut py)?.is_low() != low;
        if changes {
            let words = held(&mut py)?.width() * held(&mut py)?.height() / 2;
            py.charge(words);
            if let Some(frame) = py.commit::<ProcessState>()?.screen.frame.as_mut() {
                frame.set_low(low);
            }
        }
        Ok(handle)
    }

    /// The frame that the app has. `OSError(EPERM)` without one, which is in
    /// `on_exit` while a page covers the screen.
    fn held<'p>(py: &'p mut Py) -> Result<&'p Pixels<'static>, Fault> {
        if py.ask_as::<ProcessState>()?.screen.frame.is_none() {
            return Err(py.raise(Error::NotPermitted));
        }
        let state = py.ask_as::<ProcessState>()?;
        state.screen.frame.as_ref().ok_or(Fault::Corrupt)
    }

    fn colour(py: &mut Py, value: i32) -> Result<u16, Fault> {
        u16::try_from(value).map_err(|_| py.raise(Error::Raised(zeniba_py::object::VALUE_ERROR)))
    }

    /// Draws into the frame that the app has, after [`held`] has found it.
    fn draw(py: Py, with: impl FnOnce(&mut Pixels<'static>)) -> Result<(), Fault> {
        if let Some(frame) = py.commit::<ProcessState>()?.screen.frame.as_mut() {
            with(frame);
        }
        Ok(())
    }

    /// Fills the screen.
    #[py_method(Frame, keywords)]
    pub fn clear(
        mut py: Py,
        _this: Handle<Frame>,
        #[py(default = 0)] colour: i32,
    ) -> Result<(), Fault> {
        let colour = self::colour(&mut py, colour)?;
        let frame = held(&mut py)?;
        let words = frame.width() * frame.height() / 2;
        py.charge(words);
        draw(py, |frame| frame.clear(colour))
    }

    /// Fills the rectangle of `w` by `h` pixels whose top left corner is at
    /// `x`, `y`. What lies outside the screen is left out.
    #[py_method(Frame)]
    pub fn fill_rect(
        mut py: Py,
        _this: Handle<Frame>,
        x: i32,
        y: i32,
        w: i32,
        h: i32,
        colour: i32,
    ) -> Result<(), Fault> {
        let colour = self::colour(&mut py, colour)?;
        let words = held(&mut py)?.clipped(x.into(), y.into(), w.into(), h.into()) / 2;
        py.charge(words);
        let (width, height) = (w.try_into().unwrap_or(0), h.try_into().unwrap_or(0));
        draw(py, |frame| frame.fill_rect(x, y, width, height, colour))
    }

    /// Writes one line of text with its top left corner at `x`, `y`, each pixel
    /// of the font `scale` pixels wide and high. Only the first 256 bytes are
    /// drawn.
    #[py_method(Frame, keywords)]
    pub fn text(
        mut py: Py,
        _this: Handle<Frame>,
        text: Head,
        x: i32,
        y: i32,
        #[py(default = 0xFFFF)] colour: i32,
        #[py(default = 1)] scale: i32,
    ) -> Result<(), Fault> {
        let colour = self::colour(&mut py, colour)?;
        let scale = u32::try_from(scale).unwrap_or(0);
        // More than is drawn, so that the cut is at a character.
        let mut head = [0; TEXT_MAX + 4];
        let text = py.start_of(text, &mut head)?;
        let end = text.floor_char_boundary(TEXT_MAX);
        let text = text.get(..end).unwrap_or_default();
        let size = i64::from(scale);
        let across = (text.chars().count() as i64).saturating_mul(advance(scale) as i64);
        // The box of the line, which is no less than what is written.
        let box_of = held(&mut py)?.clipped(x.into(), y.into(), across, GLYPH_H as i64 * size);
        py.charge(box_of / 2 + text.len() / 4);
        draw(py, |frame| frame.text(x, y, text, scale, colour))
    }

    /// Shows the frame, and waits until the app has it again. Under a system
    /// page that is when the page is gone.
    #[py_method(Frame, finish = presented)]
    pub fn present(mut py: Py, _this: Handle<Frame>) -> Result<Waits<()>, Fault> {
        held(&mut py)?;
        let state = py.commit::<ProcessState>()?;
        let operation = state.new_operation();
        state.wait(Wait::Frame { operation });
        state.screen.present = true;
        state.alive = true;
        Ok(Waits::new(operation, ()))
    }

    #[py_finish]
    pub fn presented(_py: Py, _outcome: Value) -> Result<(), Fault> {
        Ok(())
    }

    /// The pixels in a row of the screen.
    #[py_getter(Frame, returns = "int")]
    pub fn width(mut py: Py, _this: Handle<Frame>) -> Result<Value, Fault> {
        let pixels = held(&mut py)?.width() as i32;
        py.value(pixels)
    }

    /// The rows of the screen.
    #[py_getter(Frame, returns = "int")]
    pub fn height(mut py: Py, _this: Handle<Frame>) -> Result<Value, Fault> {
        let pixels = held(&mut py)?.height() as i32;
        py.value(pixels)
    }
}
