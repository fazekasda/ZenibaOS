//! The flash service over the simulated flash, for tests.

extern crate std;

use std::vec;
use std::vec::Vec;

use super::Flash;
use crate::flash::sim::Sim;
use crate::flash::{Error, Job, Part, Progress, SECTOR, Service};

/// The cells of one partition, erased.
pub fn erased(part: Part) -> Vec<u8> {
    vec![0xff; part.size() as usize]
}

/// The sim and the service in front of it.
pub struct SimFlash<'a> {
    pub sim: Sim<'a>,
    service: Service<'static>,
}

impl<'a> SimFlash<'a> {
    pub fn new(cells: &'a mut [u8], part: Part) -> Self {
        Self {
            sim: Sim::new(cells, part.offset()),
            service: Service::new(),
        }
    }

    /// Units that reached the flash.
    pub fn units(&self) -> u32 {
        self.sim.ran
    }

    fn run(&mut self, mut job: Job<'_>) -> Result<(), Error> {
        while self.service.step(&mut job, &mut self.sim)? != Progress::Done {}
        Ok(())
    }
}

impl Flash for &mut SimFlash<'_> {
    fn read(&mut self, part: Part, offset: u32, out: &mut [u8]) -> Result<(), Error> {
        let len = u32::try_from(out.len()).map_err(|_| Error::Range)?;
        let at = part.locate(offset, len, 1)?;
        crate::flash::Port::read(&mut self.sim, at, out);
        Ok(())
    }

    fn program(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), Error> {
        let job = self.service.program(&self.sim, part, offset, data)?;
        self.run(job)
    }

    fn erase(&mut self, part: Part, offset: u32, len: u32) -> Result<(), Error> {
        debug_assert!(len.is_multiple_of(SECTOR));
        let job = self.service.erase(&self.sim, part, offset, len)?;
        self.run(job)
    }

    fn write(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), Error> {
        let job = self.service.write(&self.sim, part, offset, data)?;
        self.run(job)
    }
}
