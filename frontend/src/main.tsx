import React from 'react';
import {createRoot} from 'react-dom/client';
import './style.css';
import './production.css';
import './production-motion.css';
import CV610Console from './CV610Console';
createRoot(document.getElementById('root')!).render(<CV610Console/>);
