import { createContext } from 'react'

/** What the story allows itself: motion (entrances, count-up) and the mouse extras. */
export interface StoryMotion {
  /** Count-up numbers and other script-driven motion. Off in a still render and under reduced motion. */
  animate: boolean
}

export const StoryMotionContext = createContext<StoryMotion>({ animate: false })
